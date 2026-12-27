// The view model owns all run state, including Settings operations, so they stay in one file.
// swiftlint:disable file_length

import AppKit
import Combine
import Foundation
import UniformTypeIdentifiers

enum RunOutcome: Equatable {
    case succeeded
    case failed(String)
    case cancelled
}

/// The most recent action run, shown in the activity card of its title.
struct RunRecord: Equatable {
    let titleID: String
    let actionID: String
    let actionLabel: String
    var outcome: RunOutcome?
    /// Path parsed from a diagnostics run's "Diagnostics report:" line.
    var reportPath: String?
    /// URL parsed from a diagnostics run's "Report form:" line.
    var reportFormURL: URL?
    /// Plain-words next step for a recognised failure signature, shown above the log.
    var failureHint: String?
    /// True when Report a Problem started the run, so finishing it opens the form.
    var opensReportForm = false
}

/// Console output and progress of the running action. Separate from `HubViewModel` so the
/// ~10 flushes a second invalidate only the activity views that read it.
@MainActor
final class InstallerActivity: ObservableObject {
    @Published private(set) var log = InstallerLog()
    @Published private(set) var progress = InstallerProgress()
    @Published private(set) var logRevision = 0

    func reset() {
        log.reset()
        progress = InstallerProgress()
        logRevision += 1
    }

    func append(_ output: String) {
        log.append(output)
        progress = InstallerProgress.parse(log)
        logRevision += 1
    }
}

@MainActor
final class HubViewModel: ObservableObject {
    /// Output is applied in batches so curl's progress bar cannot make the UI stutter.
    static let flushInterval: Duration = .milliseconds(100)
    static let reportPrefix = "Diagnostics report: "
    static let reportFormPrefix = "Report form: "

    @Published private(set) var snapshot: HubSnapshot?
    @Published private(set) var message: String?
    /// What the last reload reported; every successful reload replaces or clears it.
    @Published private(set) var reloadMessage: String?
    @Published private(set) var runningAction: String?
    @Published private(set) var runningTitleID: String?
    @Published private(set) var activityTitleID: String?
    @Published private(set) var lastRun: RunRecord?
    @Published private(set) var cancelling = false
    @Published var selectedTitleID: String? {
        didSet {
            if let selectedTitleID { defaults.set(selectedTitleID, forKey: HubDefaults.selectedTitle) }
        }
    }
    /// True while `trackmania-mac hub migrate` moves files of an earlier release.
    @Published private(set) var migrating = false
    /// Why the last move did not finish; cleared when a new one starts.
    @Published private(set) var migrationFailure: String?
    /// How the last Settings operation ended; cleared when the next one starts.
    @Published private(set) var settingsStatus: SettingsStatus?
    /// A title action waiting for the player's answer (HubTitleCommands.swift).
    @Published var pendingRequest: TitleRequest?

    /// Not published by the view model: only views that show output observe it.
    let activity = InstallerActivity()

    /// Called when a run or the move ends and the UI is idle again (the quit flow waits on it).
    var onIdle: (() -> Void)?
    /// Asks whether to add a title's community tracks: true or false, or nil to cancel the
    /// import. Replaced in tests.
    var confirmTrackPack: (HubTitle, HubTrackPack) -> Bool? = { HubViewModel.askTrackPack(for: $0, pack: $1) }
    /// Shows a title's installer note before the file picker: true to go on, false to cancel.
    /// Replaced in tests.
    var confirmInstallerNote: (HubTitle, String) -> Bool = { HubViewModel.askInstallerNote(for: $0, note: $1) }

    /// Names the running Settings operation (not tied to a title) for the quit prompt.
    private var settingsOperationLabel: String?
    private var activityToken: UUID?
    private var commandHandle: HubCommandHandle?
    var reloadTask: Task<Void, Never>?
    private var reloadGeneration = 0
    private var pendingOutput = ""
    private var flushTask: Task<Void, Never>?
    /// The move starts by itself once per launch; after that only "Try again" starts it.
    private var migrationAttempted = false
    // State of "Refreshing after the CD key is registered" (HubKeyRefresh.swift).
    var keyWatchTask: Task<Void, Never>?
    var lastReloadAt: ContinuousClock.Instant?
    var reloading = false
    var lastReloadFailed = false
    var activationDebounce: Duration = .seconds(2)
    var keyPollInterval: Duration = .seconds(3)
    var keyPollTimeout: Duration = .seconds(15 * 60)
    /// Replaces the snapshot reload of the key watcher in tests; returns false on failure.
    var keyWatchReload: (() async -> Bool)?
    /// App bundles whose open is still waiting on LaunchServices, and launchers still being
    /// started (`launcherOpenKey`); their buttons stay disabled.
    @Published private(set) var pendingOpens: Set<String> = []
    /// Opens an app bundle; tests replace it.
    var appOpener: @MainActor (URL) async throws -> Void = HubViewModel.openWithWorkspace
    /// Runs `hub run TITLE launcher` for a title id; tests replace it. Nil uses the backend.
    var launcherOpener: (@MainActor (String) async throws -> Void)?

    private let backend: HubBackend?
    let defaults: UserDefaults

    init(backend: HubBackend? = nil, defaults: UserDefaults = .standard) {
        self.defaults = defaults
        if let backend {
            self.backend = backend
        } else {
            do {
                self.backend = try HubBackend.bundled()
            } catch {
                self.backend = nil
                message = error.localizedDescription
            }
        }
    }

    func reload(clearMessage: Bool = true) {
        guard let backend else { return }
        if clearMessage {
            message = nil
            reloadMessage = nil
        }
        // Only the latest reload may publish; an older one finishing late must not overwrite it.
        reloadTask?.cancel()
        reloadGeneration += 1
        let generation = reloadGeneration
        reloading = true
        lastReloadAt = .now
        lastReloadFailed = false
        reloadTask = Task { [weak self] in
            do {
                let snapshot = try await backend.snapshot()
                guard let self, !Task.isCancelled, generation == reloadGeneration else { return }
                reloading = false
                apply(snapshot)
            } catch HubBackendError.cancelled {
                return
            } catch {
                guard let self, !Task.isCancelled, generation == reloadGeneration else { return }
                reloading = false
                lastReloadFailed = true
                // Keep any previous snapshot on screen; just report the problem.
                reloadMessage = error.localizedDescription
            }
        }
    }

    func apply(_ snapshot: HubSnapshot) {
        self.snapshot = snapshot
        if Self.shouldMigrate(snapshot, attempted: migrationAttempted, busy: migrating || runningAction != nil) {
            migrate()
        }
        let resolved = Self.resolvedSelection(
            current: selectedTitleID, stored: defaults.string(forKey: HubDefaults.selectedTitle), in: snapshot.titles)
        if resolved != selectedTitleID { selectedTitleID = resolved }
        let count = snapshot.skippedTitles.count
        reloadMessage = switch count {
        case 0: nil
        case 1: String(localized: "1 title could not be read and was skipped.")
        default: String(localized: "\(count) titles could not be read and were skipped.")
        }
    }

    /// `label` names the chosen dialog button in the activity card and notifications.
    func run(_ action: HubAction, for title: HubTitle, source: URL? = nil, runtime: RuntimeSource? = nil,
             includeSaves: Bool = false, label: String? = nil, opensReportForm: Bool = false,
             appName: String? = nil, resetAppName: Bool = false, trackPack: Bool? = nil,
             openplanet: Bool? = nil) {
        guard let backend, runningAction == nil else { return }
        stopWatchingCDKey()
        if action.kind == .install || action.kind == .import { Notifier.requestAuthorizationOnce() }
        runningAction = action.id
        settingsOperationLabel = nil
        settingsStatus = nil
        runningTitleID = title.id
        activityTitleID = title.id
        cancelling = false
        let actionLabel = label ?? action.label
        lastRun = RunRecord(titleID: title.id, actionID: action.id, actionLabel: actionLabel,
                            opensReportForm: opensReportForm)
        let token = UUID()
        activityToken = token
        let handle = HubCommandHandle()
        commandHandle = handle
        message = nil
        reloadMessage = nil
        resetLog()
        let flags = Self.echoedFlags(runtime: runtime, includeSaves: includeSaves, appName: appName,
                                     resetAppName: resetAppName, trackPack: trackPack, openplanet: openplanet)
        enqueue("$ trackmania-mac hub run \(title.id) \(action.id)\(flags)\n")
        Task { [weak self] in
            guard let self else { return }
            var outcome = RunOutcome.succeeded
            var output = ""
            do {
                output = try await backend.run(titleID: title.id, actionID: action.id, source: source, runtime: runtime,
                                               includeSaves: includeSaves, appName: appName,
                                               resetAppName: resetAppName, trackPack: trackPack,
                                               openplanet: openplanet, handle: handle) { [weak self] chunk in
                    Task { @MainActor [weak self] in
                        guard self?.activityToken == token else { return }
                        self?.enqueue(chunk)
                    }
                }.output
            } catch HubBackendError.cancelled {
                outcome = .cancelled
            } catch HubBackendError.commandFailed(let result) {
                output = result.output
                outcome = .failed(Self.failureReason(in: output))
            } catch {
                outcome = .failed(error.localizedDescription)
                enqueue(error.localizedDescription + "\n")
            }
            finish(action: action, label: actionLabel, title: title, outcome: outcome, output: output)
        }
    }

    private func finish(action: HubAction, label: String, title: HubTitle, outcome: RunOutcome, output: String) {
        flushOutput()
        if outcome == .cancelled { enqueue("Cancelled.\n"); flushOutput() }
        lastRun?.outcome = outcome
        if case .failed = outcome {
            lastRun?.failureHint = Self.failureHint(in: output.isEmpty ? activity.log.text : output)
            persistInstallLog(title: title, action: action)
        }
        if outcome == .succeeded {
            lastRun?.reportPath = Self.reportPath(in: output)
            lastRun?.reportFormURL = Self.reportFormURL(in: output)
            if lastRun?.opensReportForm == true { presentReport() }
        }
        // Every exit path, including cancellation, must leave the UI idle.
        runningAction = nil
        runningTitleID = nil
        commandHandle = nil
        cancelling = false
        switch outcome {
        case .succeeded: Notifier.notify(title: title.name, body: String(localized: "Finished: \(label)"))
        case .failed: Notifier.notify(title: title.name, body: String(localized: "Failed: \(label)"))
        case .cancelled: break
        }
        reload(clearMessage: false)
        onIdle?()
    }

    /// The installer's `error:` line, else the last line of output.
    static func failureReason(in output: String) -> String {
        var log = InstallerLog()
        log.append(output)
        let parsed = InstallerProgress.parse(log)
        return parsed.error ?? parsed.stage ?? String(localized: "The action failed.")
    }

    static func reportPath(in output: String) -> String? {
        output.split(whereSeparator: \.isNewline).reversed()
            .first { $0.hasPrefix(reportPrefix) }
            .map { String($0.dropFirst(reportPrefix.count)).trimmingCharacters(in: .whitespaces) }
    }

    /// Cancels the running action, if any. The run task resets the running state when the process ends.
    func cancelRunning() {
        guard runningAction != nil else { return }
        cancelling = true
        commandHandle?.cancel()
    }

    var runningActionLabel: String? {
        runningAction == nil ? nil : (settingsOperationLabel ?? lastRun?.actionLabel)
    }

    func reveal(path: String) {
        NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: path)])
    }

    /// The backend alone knows where logs live; the snapshot reports it.
    private var reportedLogsPath: String? {
        snapshot?.titles.lazy.compactMap { $0.locations?.logs }.first
    }

    /// The logs folder exists, so Open Logs Folder has something to show.
    var canOpenLogs: Bool { reportedLogsPath.map { FileManager.default.fileExists(atPath: $0) } ?? false }
    var canReload: Bool { backend != nil }

    /// Does nothing when the folder is missing, except in Settings, where `pane` shows why.
    func openLogsFolder(reportingIn pane: SettingsTab? = nil) {
        guard let path = reportedLogsPath, FileManager.default.fileExists(atPath: path) else {
            if let pane { settingsStatus = SettingsStatus(pane: pane, outcome: .failed(String(localized: "There are no logs yet."))) }
            return
        }
        NSWorkspace.shared.open(URL(fileURLWithPath: path))
    }

    // MARK: Output batching

    private func resetLog() {
        flushTask?.cancel()
        flushTask = nil
        pendingOutput = ""
        activity.reset()
    }

    private func enqueue(_ chunk: String) {
        guard !chunk.isEmpty else { return }
        pendingOutput += chunk
        guard flushTask == nil else { return }
        flushTask = Task { [weak self] in
            try? await Task.sleep(for: Self.flushInterval)
            guard !Task.isCancelled else { return }
            self?.flushOutput()
        }
    }

    func flushOutput() {
        flushTask?.cancel()
        flushTask = nil
        guard !pendingOutput.isEmpty else { return }
        activity.append(pendingOutput)
        pendingOutput = ""
    }

    /// An action or the move of an earlier release's files runs, or that move still waits.
    var isBusy: Bool { runningAction != nil || migrating || snapshot?.migration?.waiting == true }

    func isRunning(_ title: HubTitle) -> Bool {
        runningTitleID == title.id
    }

    func message(for title: HubTitle) -> String? {
        (activityTitleID == title.id ? message : nil) ?? reloadMessage
    }

    func run(for title: HubTitle) -> RunRecord? {
        lastRun?.titleID == title.id ? lastRun : nil
    }
}

// MARK: Import

extension HubViewModel {
    /// The flags a run echoes in its log line. Built piece by piece: one long
    /// expression timed out the type checker on CI.
    static func echoedFlags(runtime: RuntimeSource?, includeSaves: Bool, appName: String?,
                            resetAppName: Bool, trackPack: Bool?, openplanet: Bool? = nil) -> String {
        var flags = ""
        if let runtime { flags += " --runtime \(runtime.rawValue)" }
        if includeSaves { flags += " --include-saves" }
        if let appName { flags += " --app-name=\(appName)" }
        if resetAppName { flags += " --reset-app-name" }
        if let trackPack { flags += trackPack ? " --track-pack on" : " --track-pack off" }
        if let openplanet { flags += openplanet ? " --openplanet on" : " --openplanet off" }
        return flags
    }

    /// False when the title's installer note was shown and the player cancelled.
    func shouldContinueImport(for title: HubTitle) -> Bool {
        guard let note = title.installerNote else { return true }
        return confirmInstallerNote(title, note)
    }

    /// The alert's first button, named for what the picker that follows takes.
    static func installerNoteButton(for kind: InstallerKind?) -> String {
        switch kind {
        case .archive: String(localized: "Choose Archive…")
        default: String(localized: "Choose Installer…")
        }
    }

    static func askInstallerNote(for title: HubTitle, note: String) -> Bool {
        let alert = NSAlert()
        alert.messageText = String(localized: "Install \(title.name)")
        alert.informativeText = note
        alert.addButton(withTitle: installerNoteButton(for: title.kind))
        alert.addButton(withTitle: String(localized: "Cancel"))
        return alert.runModal() == .alertFirstButtonReturn
    }

    func chooseImportSource(for title: HubTitle, action: HubAction) {
        guard shouldContinueImport(for: title) else { return }
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = false
        switch title.kind {
        case .steamCopy:
            panel.canChooseDirectories = true
            panel.canChooseFiles = false
            panel.message = String(localized: "Choose the TrackMania game folder inside steamapps/common")
            panel.prompt = String(localized: "Copy Game")
        case .archive:
            panel.canChooseDirectories = false
            panel.canChooseFiles = true
            panel.allowedContentTypes = [.zip]
            panel.message = String(localized: "Choose the game's .zip archive")
            panel.prompt = String(localized: "Install")
        case .online, .onlineRetail, .onlineTrial, .diskImage, .ubisoftConnect, .unknown, nil:
            // The backend mounts a disc image and finds the setup in a disc folder.
            panel.canChooseDirectories = true
            panel.canChooseFiles = true
            panel.allowedContentTypes = ["iso", "dmg", "exe"].compactMap { UTType(filenameExtension: $0) }
                + [.folder]
            panel.message = String(localized: "Choose the game disc image (.iso or .dmg), a folder with the disc's files, or its Setup.exe")
            panel.prompt = String(localized: "Run Installer")
        }
        guard panel.runModal() == .OK, let url = panel.url else { return }
        guard case .run(let trackPack) = importChoice(for: title) else { return }
        run(action, for: title, source: url, trackPack: trackPack)
    }

    enum ImportChoice: Equatable {
        case cancel
        /// Run the import; `trackPack` is nil for a title without community tracks.
        case run(trackPack: Bool?)
    }

    /// Whether to run an import, and with or without the title's community tracks.
    func importChoice(for title: HubTitle) -> ImportChoice {
        guard let pack = title.trackPack else { return .run(trackPack: nil) }
        guard let choice = confirmTrackPack(title, pack) else { return .cancel }
        return .run(trackPack: choice)
    }

    /// The prompt after the file picker: a checkbox for the tracks, checked by default.
    static func askTrackPack(for title: HubTitle, pack: HubTrackPack) -> Bool? {
        let alert = NSAlert()
        alert.messageText = String(localized: "Install \(title.name)")
        alert.informativeText = String(localized: "The tracks were shared by players on TM Track Exchange. They download from a copy on archive.org and go into your saves folder.")
        let checkbox = NSButton(checkboxWithTitle: pack.checkboxTitle, target: nil, action: nil)
        checkbox.state = .on
        alert.accessoryView = checkbox
        alert.addButton(withTitle: String(localized: "Install"))
        alert.addButton(withTitle: String(localized: "Cancel"))
        guard alert.runModal() == .alertFirstButtonReturn else { return nil }
        return checkbox.state == .on
    }
}

// MARK: Report a problem

extension HubViewModel {
    /// The backend's redacted form URL, accepted only for this repository's new-issue page.
    static func reportFormURL(in output: String) -> URL? {
        guard let line = output.split(whereSeparator: \.isNewline).reversed()
            .first(where: { $0.hasPrefix(reportFormPrefix) }),
            let url = URL(string: String(line.dropFirst(reportFormPrefix.count)).trimmingCharacters(in: .whitespaces)),
            url.scheme == "https", url.host == HubLinks.repository.host,
            url.path == HubLinks.repository.path + "/issues/new",
            url.query?.isEmpty == false else { return nil }
        return url
    }

    /// Reveals the saved report and opens the pre-filled form, or the blank one when the URL is unusable.
    private func presentReport() {
        if let path = lastRun?.reportPath { reveal(path: path) }
        NSWorkspace.shared.open(lastRun?.reportFormURL ?? HubLinks.newIssue)
    }

    /// Runs diagnostics for `title`; the form opens when it finishes.
    func reportProblem(for title: HubTitle) {
        guard let action = title.diagnosticsAction else { return }
        run(action, for: title, label: String(localized: "Report a Problem"), opensReportForm: true)
    }

    /// Help menu entry: reports for the selected title, else opens the blank form.
    func reportProblem() {
        if let title = snapshot?.titles.first(where: { $0.id == selectedTitleID }), title.diagnosticsAction != nil {
            reportProblem(for: title)
        } else {
            NSWorkspace.shared.open(HubLinks.newIssue)
        }
    }

    /// The title whose failed run can offer Report a Problem.
    static func reportableTitle(for run: RunRecord, in snapshot: HubSnapshot?, busy: Bool) -> HubTitle? {
        guard !busy, case .failed = run.outcome,
              let title = snapshot?.titles.first(where: { $0.id == run.titleID }),
              title.diagnosticsAction != nil else { return nil }
        return title
    }

    func reportableTitle(for run: RunRecord) -> HubTitle? {
        Self.reportableTitle(for: run, in: snapshot, busy: runningAction != nil)
    }

    /// A plain-words next step when the output shows a runtime file vanished or
    /// changed after the archive's checksum already passed: antivirus software
    /// removing Wine files is the usual cause (issue #77). The generic
    /// incomplete-runtime line alone never matches, so unrelated failures get
    /// no hint. The folder named is the default data folder; an environment
    /// override makes it approximate, which is acceptable for a hint.
    static func failureHint(in output: String) -> String? {
        let signatures = [
            "SHA256SUMS inventory differs",
            "Runtime file SHA-256 mismatch",
            "Missing required runtime file",
            "Runtime binary is not executable"
        ]
        // The signatures are ASCII, so compare bytes: a grapheme-aware search is slow on a
        // long log and misses a signature that a combining mark happens to follow.
        let bytes = Data(output.utf8)
        guard signatures.contains(where: { bytes.range(of: Data($0.utf8)) != nil }) else { return nil }
        return String(localized: """
            A file may have been removed by antivirus software. Exclude \
            ~/Library/TrackManiaMacOS in your antivirus settings, then install again.
            """)
    }

    /// The install log's file name for a title, mirroring `hub_paths.log_name`
    /// for the install action in `src/python/trackmania_mac/hub/paths.py`.
    static func installLogName(titleID: String) -> String {
        titleID == "tmnf" ? "install.log" : "\(titleID)-install.log"
    }

    /// Saves a failed install's output where the diagnostics report collects
    /// it, so Report a Problem after a failed first install carries the error
    /// that the ephemeral activity log would otherwise lose.
    private func persistInstallLog(title: HubTitle, action: HubAction) {
        guard action.id.hasPrefix("install") || action.id == "import",
              let logs = title.locations?.logs,
              !activity.log.text.isEmpty else { return }
        let directory = URL(fileURLWithPath: logs)
        let url = directory.appendingPathComponent(Self.installLogName(titleID: title.id))
        try? FileManager.default.createDirectory(
            at: directory, withIntermediateDirectories: true)
        try? activity.log.text.write(to: url, atomically: true, encoding: .utf8)
    }
}

// MARK: Selection

extension HubViewModel {
    /// Keeps a selection that is still in the snapshot; else the stored one if present; else the default.
    static func resolvedSelection(current: String?, stored: String?, in titles: [HubTitle]) -> String? {
        if let current, titles.contains(where: { $0.id == current }) { return current }
        if let stored, titles.contains(where: { $0.id == stored }) { return stored }
        return titles.defaultSelection?.id
    }
}

// MARK: Rename apps

extension HubViewModel {
    /// Renames the installed apps of `title`; `nil` restores the default name. The result shows in
    /// the title's activity card, and the backend validates the name.
    func renameApps(title: HubTitle, to name: String?) {
        let action = HubAction(id: "rename-apps", label: String(localized: "Rename App"), kind: .apps)
        run(action, for: title, appName: name, resetAppName: name == nil)
    }
}

// MARK: Settings operations

/// The result of the last Settings change, shown only on the tab that made it.
struct SettingsStatus: Equatable {
    enum Outcome: Equatable {
        case done(String)
        case failed(String)
    }

    var pane: SettingsTab
    var outcome: Outcome
}

extension HubViewModel {
    /// A failed Settings command: exit 75 means a game or another operation is running.
    static func settingsFailure(_ result: HubCommandResult) -> String {
        if result.status == HubBackend.busyStatus {
            return String(localized: "A game or another operation is running. Try again when it has finished.")
        }
        return failureReason(in: result.failureText)
    }

    /// Deletes what the backend lists for `kind`, then reloads the snapshot.
    func clean(_ kind: HubCleanKind) {
        let label: String
        switch kind {
        case .downloads: label = String(localized: "Clear Downloads")
        case .runtimes: label = String(localized: "Remove Old Runtimes")
        case .logs: label = String(localized: "Clear Logs")
        }
        performSettingsOperation(pane: .storage, label: label, done: String(localized: "Finished: \(label)")) { backend, handle in
            try await backend.clean(kind, handle: handle)
        }
    }

    /// Sends only the changed defaults through `hub run TITLE set-defaults`.
    func setDefaults(title: String, windowSize: String? = nil, audio: Bool? = nil, x87: Bool? = nil,
                     resolution: String? = nil, frameRate: String? = nil) {
        guard windowSize != nil || audio != nil || x87 != nil || resolution != nil || frameRate != nil else { return }
        let label = String(localized: "Apply Game Defaults")
        performSettingsOperation(pane: .games, label: label, done: String(localized: "Game defaults saved.")) { backend, handle in
            try await backend.run(titleID: title, actionID: "set-defaults", windowSize: windowSize,
                                  audio: audio, x87: x87, resolution: resolution, frameRate: frameRate,
                                  handle: handle)
        }
    }

    private func performSettingsOperation(
        pane: SettingsTab, label: String, done: String,
        _ command: @escaping @Sendable (HubBackend, HubCommandHandle) async throws -> HubCommandResult
    ) {
        guard let backend, !isBusy else { return }
        runningAction = "settings"
        settingsOperationLabel = label
        runningTitleID = nil
        cancelling = false
        settingsStatus = nil
        message = nil
        let handle = HubCommandHandle()
        commandHandle = handle
        Task { [weak self] in
            var outcome = SettingsStatus.Outcome.done(done)
            do {
                _ = try await command(backend, handle)
            } catch HubBackendError.cancelled {
                outcome = .failed(String(localized: "Cancelled."))
            } catch HubBackendError.commandFailed(let result) {
                outcome = .failed(Self.settingsFailure(result))
            } catch {
                outcome = .failed(error.localizedDescription)
            }
            guard let self else { return }
            runningAction = nil
            settingsOperationLabel = nil
            commandHandle = nil
            cancelling = false
            settingsStatus = SettingsStatus(pane: pane, outcome: outcome)
            reload(clearMessage: false)
            onIdle?()
        }
    }
}

// MARK: Moving files of an earlier release

extension HubViewModel {
    /// The move starts by itself when the backend reports one, once, with nothing else running.
    static func shouldMigrate(_ snapshot: HubSnapshot, attempted: Bool, busy: Bool) -> Bool {
        snapshot.migration?.state == .pending && !attempted && !busy
    }

    /// Moves files of an earlier release into the data folder, then reloads.
    func migrate() {
        guard let backend, !migrating, runningAction == nil else { return }
        stopWatchingCDKey()
        migrating = true
        migrationAttempted = true
        migrationFailure = nil
        message = nil
        resetLog()
        enqueue("$ trackmania-mac hub migrate\n")
        let handle = HubCommandHandle()
        Task { [weak self] in
            var failure: String?
            do {
                _ = try await backend.migrate(handle: handle) { [weak self] chunk in
                    Task { @MainActor [weak self] in self?.enqueue(chunk) }
                }
            } catch HubBackendError.commandFailed(let result) {
                failure = Self.failureReason(in: result.output)
            } catch {
                failure = error.localizedDescription
            }
            guard let self else { return }
            flushOutput()
            migrating = false
            migrationFailure = failure
            reload(clearMessage: false)
            onIdle?()
        }
    }
}

// MARK: Opening apps

// In this file so it can set the view model's private(set) state.
extension HubViewModel {
    func openApp(at path: String, for title: HubTitle) {
        activityTitleID = title.id
        let url = URL(fileURLWithPath: path)
        guard FileManager.default.fileExists(atPath: url.path) else {
            message = String(localized: "This app has not been installed yet.")
            return
        }
        guard !pendingOpens.contains(path) else { return }
        // The wrappers are scripts that never check in with LaunchServices, so an open can
        // take up to 30 s to report back. It is awaited, so the main actor stays free during
        // that wait, and the key watch starts now rather than after it.
        pendingOpens.insert(path)
        var watch: Task<Void, Never>?
        if title.needsCDKey || title.showsRegisterKey {
            watchForCDKey(titleID: title.id)
            watch = keyWatchTask
        }
        let opener = appOpener
        Task {
            defer { pendingOpens.remove(path) }
            do {
                try await opener(url)
            } catch {
                // Only the watch this open started; a later open may have replaced it.
                if let watch, keyWatchTask == watch { stopWatchingCDKey() }
                message = String(localized: "macOS could not open \(url.lastPathComponent).")
                    + " " + error.localizedDescription
            }
        }
    }

    /// The pending-open key of a title's launcher; app bundles use their path.
    static func launcherOpenKey(_ titleID: String) -> String { "launcher:\(titleID)" }

    /// Opens the title's own launcher through `hub run TITLE launcher`, which starts it and returns
    /// at once. Like opening an app, it starts the key watch for a title still missing its key.
    func openLauncher(for title: HubTitle) {
        activityTitleID = title.id
        let key = Self.launcherOpenKey(title.id)
        guard !pendingOpens.contains(key) else { return }
        let opener: @MainActor (String) async throws -> Void
        if let launcherOpener {
            opener = launcherOpener
        } else if let backend {
            opener = { titleID in _ = try await backend.run(titleID: titleID, actionID: "launcher") }
        } else {
            return
        }
        pendingOpens.insert(key)
        var watch: Task<Void, Never>?
        if title.needsCDKey || title.showsRegisterKey {
            watchForCDKey(titleID: title.id)
            watch = keyWatchTask
        }
        Task {
            defer { pendingOpens.remove(key) }
            do {
                try await opener(title.id)
            } catch {
                if let watch, keyWatchTask == watch { stopWatchingCDKey() }
                if case let HubBackendError.commandFailed(result) = error {
                    message = Self.settingsFailure(result)
                } else {
                    message = error.localizedDescription
                }
            }
        }
    }

    /// Opens an app bundle through LaunchServices, suspending rather than blocking; tests replace it.
    static func openWithWorkspace(_ url: URL) async throws {
        _ = try await NSWorkspace.shared.openApplication(at: url, configuration: NSWorkspace.OpenConfiguration())
    }
}

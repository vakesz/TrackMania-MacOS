import SwiftUI

struct SettingsView: View {
    @ObservedObject var model: HubViewModel
    @AppStorage(HubDefaults.checkForUpdates) private var checkForUpdates = true
    @AppStorage(HubDefaults.settingsTab) private var tab = SettingsTab.general
    @State private var pendingClean: HubCleanKind?

    private var busy: Bool { model.isBusy }
    private var storage: HubStorage? { model.snapshot?.storage }

    var body: some View {
        TabView(selection: $tab) {
            pane(.general) {
                Section("Updates") {
                    Toggle("Check for updates automatically", isOn: $checkForUpdates)
                }
            }
            .tabItem { Label("General", systemImage: "gearshape") }
            .tag(SettingsTab.general)
            pane(.storage) {
                storageSection
                logsSection
            }
            .tabItem { Label("Storage", systemImage: "internaldrive") }
            .tag(SettingsTab.storage)
            pane(.games) { GameDefaultsSection(model: model) }
                .tabItem { Label("Games", systemImage: "gamecontroller") }
                .tag(SettingsTab.games)
            pane(.about) { AboutSection(model: model) }
                .tabItem { Label("About", systemImage: "info.circle") }
                .tag(SettingsTab.about)
        }
        .frame(width: 480)
        .confirmationDialog(confirmationTitle, isPresented: confirming, titleVisibility: .visible) {
            if let kind = pendingClean {
                Button(confirmationButton(kind), role: .destructive) { model.clean(kind) }
            }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text(confirmationMessage)
        }
    }

    /// One tab: a grouped form sized to its rows, then the result of the last change.
    private func pane<Content: View>(_ tab: SettingsTab, @ViewBuilder _ content: () -> Content) -> some View {
        Form {
            content()
            if let status = model.settingsStatus, status.pane == tab {
                Section {
                    switch status.outcome {
                    case let .done(text): Label(text, systemImage: "checkmark.circle").foregroundStyle(.secondary)
                    case let .failed(text): Label(text, systemImage: "exclamationmark.triangle").foregroundStyle(.orange)
                    }
                }
            }
        }
        .formStyle(.grouped)
        .fixedSize(horizontal: false, vertical: true)
    }

    // MARK: Storage

    private var storageSection: some View {
        Section("Storage") {
            if let error = storage?.error {
                Text(error).font(.callout).foregroundStyle(.secondary)
            }
            LabeledContent("Downloads") {
                HStack {
                    Text(HubStorage.sizeText(storage?.downloads?.bytes)).foregroundStyle(.secondary)
                    Button("Clear Downloads…") { pendingClean = .downloads }
                        .disabled(!SettingsGate.canClearDownloads(storage?.downloads, busy: busy))
                }
            }
            runtimesRow
        }
    }

    @ViewBuilder
    private var runtimesRow: some View {
        let runtimes = storage?.runtimes
        LabeledContent("Old runtimes") {
            HStack {
                Text(runtimes?.items.isEmpty == false
                     ? HubStorage.sizeText(runtimes?.removableBytes) : String(localized: "None"))
                    .foregroundStyle(.secondary)
                Button("Remove Old Runtimes…") { pendingClean = .runtimes }
                    .disabled(!SettingsGate.canRemoveRuntimes(runtimes, busy: busy))
            }
        }
        if let runtimes, !runtimes.items.isEmpty {
            Text(runtimes.items.map(\.name).joined(separator: ", ")).font(.callout).foregroundStyle(.secondary)
        }
        if let blocked = runtimes?.blocked {
            Text(blocked).font(.callout).foregroundStyle(.orange)
        }
    }

    // MARK: Logs

    private var logsSection: some View {
        Section("Logs") {
            LabeledContent("Logs folder") {
                HStack {
                    Text(HubStorage.sizeText(storage?.logs?.bytes)).foregroundStyle(.secondary)
                    Button("Open Logs Folder") { model.openLogsFolder(reportingIn: .storage) }
                        .disabled(!model.canOpenLogs)
                }
            }
            diagnosticsRow
            Button("Clear Logs…") { pendingClean = .logs }
                .disabled(!SettingsGate.canClearLogs(storage?.logs, busy: busy))
        }
    }

    @ViewBuilder
    private var diagnosticsRow: some View {
        let titles = model.snapshot?.diagnosticsTitles ?? []
        HStack {
            if titles.count > 1 {
                Menu("Save Diagnostics Report…") {
                    ForEach(titles) { title in
                        Button(title.name) { saveReport(for: title) }
                    }
                }
                .disabled(busy)
            } else {
                Button("Save Diagnostics Report…") { titles.first.map(saveReport) }
                    .disabled(busy || titles.isEmpty)
            }
            if let path = model.lastRun?.reportPath, model.lastRun?.actionID == "diagnostics" {
                Button("Show Report in Finder") { model.reveal(path: path) }
            }
        }
    }

    private func saveReport(for title: HubTitle) {
        guard let action = title.diagnosticsAction else { return }
        model.run(action, for: title)
    }

    // MARK: Confirmation

    private var confirming: Binding<Bool> {
        Binding(get: { pendingClean != nil }, set: { if !$0 { pendingClean = nil } })
    }

    private var confirmationTitle: String {
        switch pendingClean {
        case .downloads: String(localized: "Clear downloads?")
        case .runtimes: String(localized: "Remove old runtimes?")
        case .logs: String(localized: "Clear logs?")
        case nil: ""
        }
    }

    private var confirmationMessage: String {
        switch pendingClean {
        case .downloads: String(localized: "The next install downloads these files again.")
        case .runtimes: String(localized: "The runtimes no title uses are deleted. This cannot be undone.")
        case .logs: String(localized: "All log files are deleted. This cannot be undone.")
        case nil: ""
        }
    }

    private func confirmationButton(_ kind: HubCleanKind) -> String {
        switch kind {
        case .downloads: String(localized: "Clear Downloads")
        case .runtimes: String(localized: "Remove Old Runtimes")
        case .logs: String(localized: "Clear Logs")
        }
    }
}

/// Display mode, resolution, frame rate, sound and x87 acceleration of an installed title.
/// Nothing is sent until Apply.
struct GameDefaultsSection: View {
    @ObservedObject var model: HubViewModel
    @State private var selectedID: String?
    @State private var draft: GameDefaultsDraft?

    private var titles: [HubTitle] { model.snapshot?.gameDefaultTitles ?? [] }

    private var title: HubTitle? {
        Self.pickerTitle(in: titles, selectedID: selectedID, sidebarID: model.selectedTitleID)
    }

    /// The picked title, else the one selected in the sidebar, else the first.
    static func pickerTitle(in titles: [HubTitle], selectedID: String?, sidebarID: String?) -> HubTitle? {
        titles.first { $0.id == selectedID } ?? titles.first { $0.id == sidebarID } ?? titles.first
    }

    var body: some View {
        if let title, let options = title.launchOptions {
            content(title: title, options: options)
                .onChange(of: model.selectedTitleID) { _, _ in selectedID = nil; draft = nil }
        } else {
            Section("Game defaults") {
                Text("Install a game to change its defaults.").foregroundStyle(.secondary)
            }
        }
    }

    /// Display (mode, resolution, frame rate), then audio and performance.
    @ViewBuilder
    private func content(title: HubTitle, options: HubLaunchOptions) -> some View {
        let lock = SettingsGate.gameDefaultsLock(options, sessionActive: title.sessionActive)
        let locked = lock != nil || model.isBusy
        let current = Binding(get: { draft ?? GameDefaultsDraft(options) }, set: { draft = $0 })
        Section {
            Picker("Game", selection: Binding(get: { title.id }, set: { selectedID = $0; draft = nil })) {
                ForEach(titles) { Text($0.name).tag($0.id) }
            }
        } footer: {
            if lock == nil, options.needsRepair, let warning = options.reason {
                Text(warning).font(.callout).foregroundStyle(.orange)
            } else {
                Text(lock ?? String(localized: "Changes apply the next time the game starts."))
                    .font(.callout).foregroundStyle(.secondary)
            }
        }
        displaySection(current, options: options, locked: locked)
        audioSection(current, options: options, locked: locked)
        Section {
            HStack {
                Spacer()
                Button("Apply") { apply(title: title, options: options, draft: current.wrappedValue) }
                    .keyboardShortcut(.defaultAction)
                    .disabled(!SettingsGate.canApply(current.wrappedValue, options: options,
                                                     sessionActive: title.sessionActive,
                                                     busy: model.isBusy))
            }
            .onChange(of: options) { _, _ in draft = nil }
        }
    }

    private func displaySection(_ current: Binding<GameDefaultsDraft>, options: HubLaunchOptions,
                                locked: Bool) -> some View {
        let presetsLock = SettingsGate.presetsLock(options)
        let frameRateLock = SettingsGate.frameRateLock(options)
        let showsResolution = current.wrappedValue.fullscreen && options.resolutionSupported
        return Section {
            Picker("Mode", selection: current.fullscreen) {
                Text("Full screen").tag(true)
                Text("Window").tag(false)
            }
            if !current.wrappedValue.fullscreen {
                LabeledContent("Size") {
                    HStack {
                        TextField("Width", text: current.width).frame(width: 64).multilineTextAlignment(.trailing)
                        Text("×")
                        TextField("Height", text: current.height).frame(width: 64)
                    }
                    .textFieldStyle(.roundedBorder)
                    .labelsHidden()
                }
                if !current.wrappedValue.isValid {
                    Text("Enter a width and height as whole numbers above zero.")
                        .font(.callout).foregroundStyle(.orange)
                }
            }
            if showsResolution {
                Picker("Resolution", selection: current.resolution) {
                    Text("Game's setting").tag("game")
                    Text("This display").tag("native")
                    Text("This display (Retina)").tag("retina")
                }
                .disabled(presetsLock != nil)
            }
            Picker("Frame rate", selection: current.frameRate) {
                Text("Game's setting").tag("game")
                Text("Match display").tag("display")
                Text("60 fps").tag("60")
                Text("Unlimited").tag("unlimited")
            }
            .disabled(frameRateLock != nil)
        } header: {
            Text("Display")
        } footer: {
            if let note = frameRateLock ?? (showsResolution ? Self.resolutionNote : nil) {
                Text(note).font(.callout).foregroundStyle(.secondary)
            }
        }
        .disabled(locked)
    }

    static let resolutionNote = String(localized: """
        This display sets the game's full-screen resolution to this Mac's main display each time \
        the game starts. Retina is sharper and slower.
        """)

    private func audioSection(_ current: Binding<GameDefaultsDraft>, options: HubLaunchOptions,
                              locked: Bool) -> some View {
        Section("Audio and performance") {
            Group {
                Toggle("Sound", isOn: current.audio)
                Toggle("x87 acceleration", isOn: current.x87)
            }
            .disabled(locked)
            if options.renderer != "d9vk" {
                LabeledContent("Renderer") {
                    Text(options.renderer.isEmpty ? String(localized: "Unknown") : options.renderer)
                }
            }
        }
    }

    private func apply(title: HubTitle, options: HubLaunchOptions, draft: GameDefaultsDraft) {
        let changes = draft.changes(from: options)
        guard !changes.isEmpty else { return }
        model.setDefaults(title: title.id, windowSize: changes.windowSize, audio: changes.audio, x87: changes.x87,
                          resolution: changes.resolution, frameRate: changes.frameRate)
    }
}

/// Basic information about the hub app, shown on the last Settings tab.
struct AboutSection: View {
    @ObservedObject var model: HubViewModel

    private var version: String {
        AboutInfo.version(bundleVersion: UpdateChecker.bundleVersion, snapshotVersion: model.snapshot?.hubVersion)
    }

    private var runtime: String? {
        AboutInfo.runtime(model.snapshot?.storage?.runtimes?.current)
    }

    var body: some View {
        Section {
            HStack(spacing: HubSpacing.small) {
                HubIconView(size: 56)
                VStack(alignment: .leading, spacing: HubSpacing.xxSmall) {
                    Text("TrackMania Mac")
                        .font(.title3.weight(.semibold))
                    Text("One app for the TrackMania games on Apple Silicon.")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                }
            }
            .padding(.vertical, HubSpacing.xxSmall)
        }
        Section("Details") {
            LabeledContent("Version", value: version)
            if let runtime {
                LabeledContent("Runtime", value: runtime)
            }
            LabeledContent("License", value: "MIT")
        }
        Section("Support") {
            Text("TrackMania Mac is free and open source. If you find it useful, you can support ongoing development and maintenance.")
                .font(.callout)
                .foregroundStyle(.secondary)
            Link("Sponsor on GitHub", destination: HubLinks.githubSponsors)
            Link("Support on Ko-fi", destination: HubLinks.kofi)
        }
        Section {
            Link("Website", destination: HubLinks.website)
            Link("GitHub Repository", destination: HubLinks.repository)
            Link("Third-Party Licenses", destination: HubLinks.licenses)
        } header: {
            Text("Links")
        } footer: {
            Text("Independent community project, not affiliated with Nadeo or Ubisoft. Games and DirectX are downloaded from their original hosts or supplied by you.")
                .font(.callout)
                .foregroundStyle(.secondary)
        }
    }
}

/// Formatting helpers for the About tab, kept separate from the view so they are testable.
enum AboutInfo {
    static func version(bundleVersion: String?, snapshotVersion: String?) -> String {
        firstNonEmpty(bundleVersion, snapshotVersion) ?? String(localized: "Unknown")
    }

    static func runtime(_ current: String?) -> String? {
        firstNonEmpty(current)
    }

    private static func firstNonEmpty(_ values: String?...) -> String? {
        for value in values {
            if let trimmed = value?.trimmingCharacters(in: .whitespacesAndNewlines), !trimmed.isEmpty {
                return trimmed
            }
        }
        return nil
    }
}

/// The tabs of the Settings window, remembered between openings.
enum SettingsTab: String, CaseIterable {
    case general, storage, games, about
}

// The snapshot models share one decoding contract, so they stay in one file.
// swiftlint:disable file_length

import Foundation

/// A string-backed value that never fails to decode: unrecognised raw values become `unknown`.
protocol TolerantStringEnum: RawRepresentable, Decodable, Sendable where RawValue == String {
    static var unknown: Self { get }
}

extension TolerantStringEnum {
    init(from decoder: Decoder) throws {
        self = Self(rawValue: try decoder.singleValueContainer().decode(String.self)) ?? .unknown
    }
}

enum TitleStatus: String, TolerantStringEnum {
    case supported, provisional, unsupported, unknown
}

enum InstallerKind: String, TolerantStringEnum {
    case online, onlineRetail = "online-retail", onlineTrial = "online-trial", steamCopy = "steam-copy"
    case diskImage = "disk-image", archive, ubisoftConnect = "ubisoft-connect", unknown
}

enum ActionKind: String, TolerantStringEnum {
    case install, `import`, apps, verify, maintenance, destructive, unknown
}

/// Decodes one array element, recording the failure instead of aborting the whole array.
struct Lossy<Value: Decodable>: Decodable {
    let value: Value?
    let error: String?

    init(from decoder: Decoder) throws {
        do {
            value = try Value(from: decoder)
            error = nil
        } catch {
            value = nil
            self.error = Self.describe(error)
        }
    }

    private static func describe(_ error: Error) -> String {
        if case let DecodingError.keyNotFound(key, _) = error { return "missing \(key.stringValue)" }
        if case let DecodingError.typeMismatch(_, context) = error { return context.debugDescription }
        return error.localizedDescription
    }
}

extension KeyedDecodingContainer {
    func lossyArray<Value: Decodable>(_ type: Value.Type, forKey key: Key) -> [Value] {
        (try? decodeIfPresent([Lossy<Value>].self, forKey: key))?.compactMap(\.value) ?? []
    }
}

/// Whether files of an earlier release still wait to move into the shared data folder.
struct HubMigration: Decodable, Equatable {
    enum State: String, TolerantStringEnum {
        /// Nothing to move.
        case none
        /// The hub moves the files now (`trackmania-mac hub migrate`).
        case pending
        /// Nothing was moved; `reason` says why.
        case blocked
        case unknown
    }

    let state: State
    var reason: String?
    /// Part of the move has already happened: the apps of the earlier release may not
    /// work until it finishes. The CLI decides on the same field.
    var partial = false
    /// The data folder everything moves into.
    var to: String?

    /// True while titles must wait: their actions stay empty until the files have moved.
    var waiting: Bool { state != .none }
}

extension HubMigration {
    private enum CodingKeys: String, CodingKey { case state, reason, partial, to }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        state = (try? container.decodeIfPresent(State.self, forKey: .state)) ?? .unknown
        reason = try? container.decodeIfPresent(String.self, forKey: .reason)
        partial = (try? container.decodeIfPresent(Bool.self, forKey: .partial)) ?? false
        to = try? container.decodeIfPresent(String.self, forKey: .to)
    }
}

struct HubSnapshot: Decodable, Equatable {
    let schema: Int
    let titles: [HubTitle]
    let error: String?
    /// The release version (pyproject.toml) reported by the backend; absent from older backends.
    var hubVersion: String?
    /// Descriptions of title entries that could not be decoded and were skipped.
    var skippedTitles: [String] = []
    /// Absent means nothing to move.
    var migration: HubMigration?
    /// Disk use of downloads, runtimes and logs; absent from older backends.
    var storage: HubStorage?
    /// The connected controllers Wine can pass to the games; absent from older backends.
    var controllers: HubControllers?
}

extension HubSnapshot {
    private enum CodingKeys: String, CodingKey {
        case schema, titles, error, hubVersion, migration, storage, controllers
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        schema = try container.decode(Int.self, forKey: .schema)
        error = try? container.decodeIfPresent(String.self, forKey: .error)
        hubVersion = try? container.decodeIfPresent(String.self, forKey: .hubVersion)
        migration = try? container.decodeIfPresent(HubMigration.self, forKey: .migration)
        storage = try? container.decodeIfPresent(HubStorage.self, forKey: .storage)
        controllers = try? container.decodeIfPresent(HubControllers.self, forKey: .controllers)
        let entries = try? container.decodeIfPresent([Lossy<HubTitle>].self, forKey: .titles)
        titles = (entries ?? []).compactMap(\.value)
        skippedTitles = (entries ?? []).enumerated().compactMap { index, entry in
            entry.error.map { "entry \(index): \($0)" }
        }
    }
}

/// The connected controllers Wine's HID driver opens, as the backend lists them (`ioreg`, no Wine).
/// `error` says why the list could not be made; then `devices` is empty.
struct HubControllers: Decodable, Equatable {
    let devices: [HubController]
    let error: String?

    init(devices: [HubController], error: String? = nil) {
        self.devices = devices
        self.error = error
    }

    private enum CodingKeys: String, CodingKey { case devices, error }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        devices = c.lossyArray(HubController.self, forKey: .devices)
        error = try? c.decodeIfPresent(String.self, forKey: .error)
    }
}

struct HubController: Decodable, Equatable {
    let name: String
}

/// A related page the backend lists under a title's notes.
struct HubLink: Decodable, Equatable {
    let label: String
    let url: String

    /// The page to open; only an https URL is shown.
    var destination: URL? {
        guard let url = URL(string: url), url.scheme == "https", url.host != nil else { return nil }
        return url
    }
}

/// A one-time note shown before the install, with a page to read more.
struct HubInstallNotice: Decodable, Equatable {
    let text: String
    var url: String?

    /// The page to open; only an https URL is used.
    var destination: URL? {
        guard let url, let parsed = URL(string: url), parsed.scheme == "https", parsed.host != nil else { return nil }
        return parsed
    }
}

/// The player's current Openplanet choice for a title that offers it.
struct HubOpenplanet: Decodable, Equatable {
    let enabled: Bool
}

/// Community tracks the backend can add when the title is imported.
struct HubTrackPack: Decodable, Equatable {
    /// How the tracks are named, such as "about 9,000 community tracks".
    let label: String
    /// Download size in bytes.
    let size: Int64

    /// The import prompt's checkbox text.
    var checkboxTitle: String {
        let size = ByteCountFormatter.string(fromByteCount: size, countStyle: .file)
        return String(localized: "Also install \(label) (\(size) download)")
    }
}

struct HubTitle: Decodable, Equatable, Identifiable {
    let id: String
    let name: String
    var shortName: String?
    var status = TitleStatus.supported
    var notes = ""
    var link: HubLink?
    /// Where the "CD key required" notice links; nil when the title has no help page.
    var cdKeyHelp: URL?
    /// Shown before the import file picker; nil when the title has none.
    var installerNote: String?
    /// The game's own launcher the hub can open (`hub run TITLE launcher`); nil until the Game app is ready.
    var launcher: HubLauncher?
    /// Shown once before the install; nil when the title has none.
    var installNotice: HubInstallNotice?
    /// Non-nil when the title offers Openplanet; `enabled` is the player's current choice.
    var openplanet: HubOpenplanet?
    var kind: InstallerKind?
    var icon: String?
    var error: String?
    var requiresSerial: Bool?
    var sourceSize: Int64?
    /// Community tracks import can add; nil when the title has none.
    var trackPack: HubTrackPack?
    /// Short names of what the install adds to the base game, such as "CoreMod 1.0.12".
    var includes: [String] = []
    var locations: HubLocations?
    var sessionActive = false
    var state = HubInstallationState.empty
    var apps = HubApps(game: "")
    /// What an uninstall would remove, as reported by the backend; absent from older backends.
    var removal: HubRemoval?
    var actions: [HubAction] = []
    /// Defaults the game starts with; nil when the backend reports none for this title.
    var launchOptions: HubLaunchOptions?
    /// Names of the installed apps; nil when the backend reports none (apps missing or older backend).
    var appNames: HubAppNames?

    /// Why the app cannot be renamed now, else nil. The app would be replaced while running.
    var renameAppsLock: String? {
        guard let appNames else { return nil }
        if sessionActive { return String(localized: "Quit the game to rename its app.") }
        if !appNames.editable { return appNames.reason ?? String(localized: "The app cannot be renamed now.") }
        return nil
    }
}

extension HubTitle {
    private enum CodingKeys: String, CodingKey {
        case id, name, shortName, status, notes, link, cdKeyHelp, installerNote, kind, icon, error
        case launcher, installNotice, openplanet
        case requiresSerial, sourceSize, trackPack, includes, locations, sessionActive, state, apps, removal, actions, launchOptions, appNames
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        name = (try? c.decodeIfPresent(String.self, forKey: .name)) ?? id
        shortName = try? c.decodeIfPresent(String.self, forKey: .shortName)
        status = (try? c.decodeIfPresent(TitleStatus.self, forKey: .status)) ?? .unknown
        notes = (try? c.decodeIfPresent(String.self, forKey: .notes)) ?? ""
        link = try? c.decodeIfPresent(HubLink.self, forKey: .link)
        cdKeyHelp = (try? c.decodeIfPresent(String.self, forKey: .cdKeyHelp)).flatMap { $0 }
            .flatMap(URL.init(string:)).flatMap { $0.scheme == "https" ? $0 : nil }
        installerNote = (try? c.decodeIfPresent(String.self, forKey: .installerNote)).flatMap { $0 }
            .flatMap { $0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? nil : $0 }
        launcher = try? c.decodeIfPresent(HubLauncher.self, forKey: .launcher)
        installNotice = try? c.decodeIfPresent(HubInstallNotice.self, forKey: .installNotice)
        openplanet = try? c.decodeIfPresent(HubOpenplanet.self, forKey: .openplanet)
        kind = try? c.decodeIfPresent(InstallerKind.self, forKey: .kind)
        icon = try? c.decodeIfPresent(String.self, forKey: .icon)
        error = try? c.decodeIfPresent(String.self, forKey: .error)
        requiresSerial = try? c.decodeIfPresent(Bool.self, forKey: .requiresSerial)
        sourceSize = try? c.decodeIfPresent(Int64.self, forKey: .sourceSize)
        trackPack = try? c.decodeIfPresent(HubTrackPack.self, forKey: .trackPack)
        includes = (try? c.decodeIfPresent([String].self, forKey: .includes)) ?? []
        locations = try? c.decodeIfPresent(HubLocations.self, forKey: .locations)
        sessionActive = (try? c.decodeIfPresent(Bool.self, forKey: .sessionActive)) ?? false
        state = (try? c.decodeIfPresent(HubInstallationState.self, forKey: .state)) ?? .empty
        apps = (try? c.decodeIfPresent(HubApps.self, forKey: .apps)) ?? HubApps(game: "")
        removal = try? c.decodeIfPresent(HubRemoval.self, forKey: .removal)
        actions = c.lossyArray(HubAction.self, forKey: .actions)
        launchOptions = try? c.decodeIfPresent(HubLaunchOptions.self, forKey: .launchOptions)
        appNames = try? c.decodeIfPresent(HubAppNames.self, forKey: .appNames)
    }
}

/// One path an uninstall removes. Swift only displays it; the backend computes and checks it.
struct HubRemovalItem: Decodable, Equatable {
    let label: String
    let path: String
}

/// The backend's uninstall preview: the paths removed and the saves folder, if any.
struct HubRemoval: Decodable, Equatable {
    let items: [HubRemovalItem]
    let saves: String?

    init(items: [HubRemovalItem] = [], saves: String? = nil) {
        self.items = items
        self.saves = saves
    }

    private enum CodingKeys: String, CodingKey { case items, saves }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        items = c.lossyArray(HubRemovalItem.self, forKey: .items)
        saves = try? c.decodeIfPresent(String.self, forKey: .saves)
    }
}

struct HubLocations: Decodable, Equatable {
    var root: String?
    var prefix: String?
    var gameDir: String?
    var userdata: String?
    var logs: String?
}

struct HubProbe: Decodable, Equatable {
    let ready: Bool
    var note: String?
}

struct HubInstallationState: Decodable, Equatable {
    var runtime: HubProbe?
    var prefix: HubProbe?
    var directx: HubProbe?
    var renderer: HubProbe?
    var game: HubProbe?
    var gameApp: HubProbe?
    /// Present only for titles whose registry entry has a cd_key_* field.
    var cdKey: HubProbe?
    /// Present only for titles that sign in through Ubisoft Connect.
    var connect: HubProbe?
    /// Present only while the title offers Openplanet and the player chose it.
    var openplanet: HubProbe?

    static let empty = HubInstallationState()
}

struct InstallationItem: Equatable, Identifiable {
    let label: String
    let ready: Bool
    var symbol = "circle"
    var note: String?
    var id: String { label }
}

/// Where the installer gets the Wine runtime when it is not installed yet.
enum RuntimeSource: String {
    case download, build
}

extension HubTitle {
    var summary: [InstallationItem] {
        // DirectX and renderer are listed for every title that reports them. A title that signs in
        // through Connect reports neither, and its list leaves them out instead of showing them red.
        let legacyProbes = state.connect == nil
        var items = [
            item(String(localized: "Runtime"), "shippingbox", state.runtime),
            item(String(localized: "Wine prefix"), "folder", state.prefix)
        ]
        if let connect = state.connect { items.append(item(String(localized: "Ubisoft Connect"), "bag", connect)) }
        if state.directx != nil || legacyProbes {
            items.append(item(String(localized: "DirectX"), "cube", state.directx))
        }
        if state.renderer != nil || legacyProbes {
            items.append(item(String(localized: "Renderer"), "display", state.renderer))
        }
        items.append(item(String(localized: "Game files"), "gamecontroller", state.game))
        if let openplanet = state.openplanet { items.append(item(String(localized: "Openplanet"), "puzzlepiece", openplanet)) }
        items.append(item(String(localized: "Game app"), "play.rectangle", state.gameApp))
        if let cdKey = state.cdKey { items.append(item(String(localized: "CD key"), "key", cdKey)) }
        return items
    }

    private func item(_ label: String, _ symbol: String, _ probe: HubProbe?) -> InstallationItem {
        let note = probe?.note.flatMap { $0.isEmpty ? nil : $0 }
        return InstallationItem(label: label, ready: probe?.ready == true, symbol: symbol, note: note)
    }

    /// Sidebar fallback when the full name does not fit: "TrackMania X" becomes "TM X".
    var compactName: String {
        let prefix = "TrackMania "
        guard name.hasPrefix(prefix), name.count > prefix.count else { return name }
        return "TM " + name.dropFirst(prefix.count)
    }

    var isSupported: Bool { status == .supported }
    /// Unsupported, or a status from a newer backend that reads as unsupported.
    /// Provisional titles are not included.
    var isUnsupported: Bool {
        switch status {
        case .unsupported, .unknown: true
        case .supported, .provisional: false
        }
    }
    /// An unknown status from a newer backend reads as unsupported.
    var supportLabel: String {
        switch status {
        case .supported: String(localized: "Supported")
        case .provisional: String(localized: "Provisional")
        case .unsupported, .unknown: String(localized: "Unsupported")
        }
    }

    /// Shown on unsupported titles (and unknown statuses) only; never keyed on a title id.
    var contributionNote: String? {
        guard isUnsupported else { return nil }
        return String(localized: """
        Please don't open an issue just to say this title doesn't work. \
        Issues and pull requests that help it run, or that bring in a proper runtime for it, are welcome.
        """)
    }

    var availability: String {
        if error != nil { return String(localized: "Needs attention") }
        if state.gameApp?.ready == true, state.game?.ready == true {
            return needsCDKey ? String(localized: "CD key required") : String(localized: "Ready to play")
        }
        if state.game?.ready == true { return String(localized: "Game files installed") }
        if state.prefix?.ready == true { return String(localized: "Platform ready") }
        return String(localized: "Not installed")
    }
}

struct HubApps: Decodable, Equatable {
    let game: String
}

/// The game's own launcher, opened with `hub run TITLE launcher`. `label` names the button,
/// such as "Open Launcher" or "Open Ubisoft Connect".
struct HubLauncher: Decodable, Equatable {
    let label: String

    init(label: String) {
        self.label = label
    }

    private enum CodingKeys: String, CodingKey { case label }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let label = try c.decode(String.self, forKey: .label).trimmingCharacters(in: .whitespacesAndNewlines)
        guard !label.isEmpty else {
            throw DecodingError.dataCorruptedError(forKey: .label, in: c, debugDescription: "empty label")
        }
        self.label = label
    }
}

struct HubAction: Decodable, Equatable, Identifiable {
    let id: String
    let label: String
    var primary = false
    let kind: ActionKind
    /// The hub asks where the runtime comes from before running it (`--runtime`).
    var runtimeChoice = false
    /// The hub offers "Also install Openplanet" before running it (`--openplanet`).
    var openplanetChoice = false
}

extension HubAction {
    private enum CodingKeys: String, CodingKey { case id, label, primary, kind, runtimeChoice, openplanetChoice }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        label = (try? c.decodeIfPresent(String.self, forKey: .label)) ?? id
        primary = (try? c.decodeIfPresent(Bool.self, forKey: .primary)) ?? false
        kind = (try? c.decodeIfPresent(ActionKind.self, forKey: .kind)) ?? .unknown
        runtimeChoice = (try? c.decodeIfPresent(Bool.self, forKey: .runtimeChoice)) ?? false
        openplanetChoice = (try? c.decodeIfPresent(Bool.self, forKey: .openplanetChoice)) ?? false
    }
}

enum PrimaryControl: Equatable {
    case play
    case action(HubAction)
}

struct ActionGroups: Equatable {
    var setup: [HubAction] = []
    var maintenance: [HubAction] = []
    var destructive: [HubAction] = []
}

extension HubTitle {
    /// Installed titles are those whose game files are in place.
    var isInstalled: Bool { state.game?.ready == true }

    /// Unsupported titles (and unknown statuses) lead with their notes, so the warning is read
    /// before the install button is used.
    var showsNotesFirst: Bool { contributionNote != nil }

    /// The setup checklist can be folded away once the game is installed. It starts folded
    /// only when every step is ready, so a broken step is never hidden.
    var setupStartsCollapsed: Bool { isInstalled && summary.allSatisfy(\.ready) }

    /// Titles that ask for a player key show a register button and a note. The key can only be
    /// entered in the game's own launcher, which the register button opens; Play cannot ask for it.
    /// Once the backend reports the key as present, the plain launcher button returns.
    var showsRegisterKey: Bool {
        requiresSerial == true && isInstalled && launcher != nil && state.cdKey?.ready != true
    }

    /// True when the backend reports a CD key probe that is not ready. Titles without the
    /// probe are never gated.
    var needsCDKey: Bool { state.cdKey.map { !$0.ready } ?? false }

    /// Play is shown but disabled until the CD key is present.
    var playEnabled: Bool { primaryControl == .play && !needsCDKey }

    /// Play when the game app and the game files are both ready (the wrappers outlive an
    /// uninstall); otherwise the backend's primary action, if it flags one.
    var primaryControl: PrimaryControl? {
        if state.gameApp?.ready == true, state.game?.ready == true { return .play }
        // Without a primary action the launcher button leads (a title whose first step is Connect).
        return actions.first(where: \.primary).map(PrimaryControl.action)
    }

    /// Everything that is not the prominent button, grouped for the More menu.
    var moreActionGroups: ActionGroups {
        var groups = ActionGroups()
        for action in actions {
            if case let .action(primary)? = primaryControl, primary.id == action.id { continue }
            switch action.kind {
            case .install, .import, .apps, .unknown: groups.setup.append(action)
            case .verify, .maintenance: groups.maintenance.append(action)
            case .destructive: groups.destructive.append(action)
            }
        }
        return groups
    }

    var installerLabel: String? {
        switch kind {
        case .online: String(localized: "Online download")
        case .onlineRetail: String(localized: "Retail installer")
        case .onlineTrial: String(localized: "Trial")
        case .steamCopy: String(localized: "Steam copy")
        case .diskImage: String(localized: "Retail disk")
        case .archive: String(localized: "Zip archive")
        case .ubisoftConnect: String(localized: "Ubisoft Connect")
        case .unknown, nil: nil
        }
    }

    /// Where the title lives on disk, for display; the first location the backend reported.
    var installLocationPath: String? {
        locations?.gameDir ?? locations?.prefix ?? locations?.root
    }

    /// The first reported location that exists, for Show in Finder.
    func finderPath(exists: (String) -> Bool = { FileManager.default.fileExists(atPath: $0) }) -> String? {
        [locations?.gameDir, locations?.prefix, locations?.root].compactMap(\.self).first(where: exists)
    }
}

struct SidebarSections {
    let installed: [HubTitle]
    let available: [HubTitle]
    let unsupported: [HubTitle]
}

extension Array where Element == HubTitle {
    /// Sidebar sections: installed titles first, then available ones, then titles that are
    /// not installed and not yet supported. Each keeps the backend order (oldest release first).
    var sidebarSections: SidebarSections {
        SidebarSections(installed: filter(\.isInstalled),
                        available: filter { !$0.isInstalled && !$0.isUnsupported },
                        unsupported: filter { !$0.isInstalled && $0.isUnsupported })
    }

    /// Titles in the order the sidebar shows them.
    var sidebarOrder: [HubTitle] {
        let sections = sidebarSections
        return sections.installed + sections.available + sections.unsupported
    }

    /// The title selected when nothing else is: the first installed one, else the first
    /// supported available one, else the first in sidebar order.
    var defaultSelection: HubTitle? {
        let sections = sidebarSections
        return sections.installed.first ?? sections.available.first(where: \.isSupported) ?? sidebarOrder.first
    }
}

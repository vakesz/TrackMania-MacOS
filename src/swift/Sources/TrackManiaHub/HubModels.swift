// The snapshot models share one decoding contract, so they stay in one file.
// swiftlint:disable file_length

import Foundation

/// A string-backed value that never fails to decode: unrecognised raw values land in `unknown`.
protocol TolerantStringEnum: RawRepresentable, Codable, Equatable, Sendable where RawValue == String {
    static var known: [Self] { get }
    init(unknown raw: String)
}

extension TolerantStringEnum {
    static func parse(_ raw: String) -> Self {
        known.first(where: { $0.rawValue == raw }) ?? Self(unknown: raw)
    }

    /// Never returns nil: unrecognised values become `unknown`.
    init?(rawValue: String) {
        self = Self.parse(rawValue)
    }

    init(from decoder: Decoder) throws {
        self = Self.parse(try decoder.singleValueContainer().decode(String.self))
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.singleValueContainer()
        try container.encode(rawValue)
    }
}

enum TitleStatus: TolerantStringEnum {
    case supported, provisional, unsupported, unknown(String)
    static let known: [TitleStatus] = [.supported, .provisional, .unsupported]
    init(unknown raw: String) { self = .unknown(raw) }
    var rawValue: String {
        switch self {
        case .supported: "supported"
        case .provisional: "provisional"
        case .unsupported: "unsupported"
        case let .unknown(raw): raw
        }
    }
}

enum InstallerKind: TolerantStringEnum {
    case online, onlineRetail, onlineTrial, steamCopy, diskImage, archive, ubisoftConnect, unknown(String)
    static let known: [InstallerKind] = [.online, .onlineRetail, .onlineTrial, .steamCopy, .diskImage, .archive, .ubisoftConnect]
    init(unknown raw: String) { self = .unknown(raw) }
    var rawValue: String {
        switch self {
        case .online: "online"
        case .onlineRetail: "online-retail"
        case .onlineTrial: "online-trial"
        case .steamCopy: "steam-copy"
        case .diskImage: "disk-image"
        case .archive: "archive"
        case .ubisoftConnect: "ubisoft-connect"
        case let .unknown(raw): raw
        }
    }
}

enum ActionKind: TolerantStringEnum {
    case install, `import`, apps, verify, maintenance, destructive, unknown(String)
    static let known: [ActionKind] = [.install, .import, .apps, .verify, .maintenance, .destructive]
    init(unknown raw: String) { self = .unknown(raw) }
    var rawValue: String {
        switch self {
        case .install: "install"
        case .import: "import"
        case .apps: "apps"
        case .verify: "verify"
        case .maintenance: "maintenance"
        case .destructive: "destructive"
        case let .unknown(raw): raw
        }
    }
}

enum IconSource: TolerantStringEnum {
    case game, bundled, unknown(String)
    static let known: [IconSource] = [.game, .bundled]
    init(unknown raw: String) { self = .unknown(raw) }
    var rawValue: String {
        switch self {
        case .game: "game"
        case .bundled: "bundled"
        case let .unknown(raw): raw
        }
    }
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
        ((try? decodeIfPresent([Lossy<Value>].self, forKey: key)) ?? nil)?.compactMap(\.value) ?? []
    }
}

/// Whether files of an earlier release still wait to move into the shared data folder.
struct HubMigration: Decodable, Equatable {
    enum State: Equatable {
        /// Nothing to move.
        case none
        /// The hub moves the files now (`trackmania-mac hub migrate`).
        case pending
        /// Nothing was moved; `reason` says why.
        case blocked
        case unknown(String)

        init(_ raw: String) {
            switch raw {
            case "none": self = .none
            case "pending": self = .pending
            case "blocked": self = .blocked
            default: self = .unknown(raw)
            }
        }
    }

    let state: State
    let reason: String?
    /// Part of the move has already happened: the apps of the earlier release may not
    /// work until it finishes. The CLI decides on the same field.
    let partial: Bool
    /// The old folders that still hold something to move.
    let from: [String]
    /// The data folder everything moves into.
    let to: String?

    init(state: State, reason: String? = nil, partial: Bool = false, from: [String] = [], to: String? = nil) {
        self.state = state
        self.reason = reason
        self.partial = partial
        self.from = from
        self.to = to
    }

    private enum CodingKeys: String, CodingKey { case state, reason, partial, from, to }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        state = State((try? container.decodeIfPresent(String.self, forKey: .state)) ?? "")
        reason = try? container.decodeIfPresent(String.self, forKey: .reason)
        partial = ((try? container.decodeIfPresent(Bool.self, forKey: .partial)) ?? nil) ?? false
        from = ((try? container.decodeIfPresent([String].self, forKey: .from)) ?? nil) ?? []
        to = try? container.decodeIfPresent(String.self, forKey: .to)
    }

    /// True while titles must wait: their actions stay empty until the files have moved.
    var waiting: Bool { state != .none }
}

struct HubSnapshot: Decodable, Equatable {
    let schema: Int
    let titles: [HubTitle]
    let error: String?
    /// Absent means nothing to move.
    let migration: HubMigration?
    /// The release version (pyproject.toml) reported by the backend; absent from older backends.
    let hubVersion: String?
    /// Descriptions of title entries that could not be decoded and were skipped.
    let skippedTitles: [String]
    /// Disk use of downloads, runtimes and logs; absent from older backends.
    let storage: HubStorage?
    /// The connected controllers Wine can pass to the games; absent from older backends.
    let controllers: HubControllers?

    init(schema: Int, titles: [HubTitle], error: String?, hubVersion: String? = nil, skippedTitles: [String] = [],
         migration: HubMigration? = nil, storage: HubStorage? = nil, controllers: HubControllers? = nil) {
        self.storage = storage
        self.controllers = controllers
        self.migration = migration
        self.hubVersion = hubVersion
        self.schema = schema
        self.titles = titles
        self.error = error
        self.skippedTitles = skippedTitles
    }

    private enum CodingKeys: String, CodingKey {
        case schema, titles, error, hubVersion, migration, storage, controllers
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        schema = try container.decode(Int.self, forKey: .schema)
        error = try? container.decodeIfPresent(String.self, forKey: .error)
        hubVersion = try? container.decodeIfPresent(String.self, forKey: .hubVersion)
        migration = (try? container.decodeIfPresent(HubMigration.self, forKey: .migration)) ?? nil
        storage = (try? container.decodeIfPresent(HubStorage.self, forKey: .storage)) ?? nil
        controllers = (try? container.decodeIfPresent(HubControllers.self, forKey: .controllers)) ?? nil
        let entries = (try? container.decodeIfPresent([Lossy<HubTitle>].self, forKey: .titles)) ?? nil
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
        let entries = (try? c.decodeIfPresent([Lossy<HubController>].self, forKey: .devices)) ?? nil
        devices = (entries ?? []).compactMap(\.value)
        error = (try? c.decodeIfPresent(String.self, forKey: .error)) ?? nil
    }
}

struct HubController: Decodable, Equatable {
    let name: String
    let transport: String?

    init(name: String, transport: String? = nil) {
        self.name = name
        self.transport = transport
    }

    private enum CodingKeys: String, CodingKey { case name, transport }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        name = try c.decode(String.self, forKey: .name)
        transport = (try? c.decodeIfPresent(String.self, forKey: .transport)) ?? nil
    }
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
    let url: String?

    /// The page to open; only an https URL is used.
    var destination: URL? {
        guard let url, let parsed = URL(string: url), parsed.scheme == "https", parsed.host != nil else { return nil }
        return parsed
    }

    init(text: String, url: String? = nil) {
        self.text = text
        self.url = url
    }

    private enum CodingKeys: String, CodingKey { case text, url }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        text = try c.decode(String.self, forKey: .text)
        url = (try? c.decodeIfPresent(String.self, forKey: .url)) ?? nil
    }
}

/// The player's current Openplanet choice for a title that offers it.
struct HubOpenplanet: Decodable, Equatable {
    let enabled: Bool

    init(enabled: Bool) { self.enabled = enabled }

    private enum CodingKeys: String, CodingKey { case enabled }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        enabled = (try? c.decodeIfPresent(Bool.self, forKey: .enabled)) ?? true
    }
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
    let shortName: String?
    let status: TitleStatus
    /// First release as YYYY-MM-DD; the backend already lists titles oldest first.
    let releaseDate: String?
    let notes: String
    let link: HubLink?
    /// Where the "CD key required" notice links; nil when the title has no help page.
    let cdKeyHelp: URL?
    /// Shown before the import file picker; nil when the title has none.
    let installerNote: String?
    let engine: String?
    let kind: InstallerKind?
    let icon: String?
    let iconSource: IconSource?
    let error: String?
    let requiresSerial: Bool?
    let sourceSize: Int64?
    /// Community tracks import can add; nil when the title has none.
    let trackPack: HubTrackPack?
    /// The game's own launcher the hub can open (`hub run TITLE launcher`); nil until the Game app is ready.
    let launcher: HubLauncher?
    /// Shown once before the install; nil when the title has none.
    let installNotice: HubInstallNotice?
    /// Non-nil when the title offers Openplanet; `enabled` is the player's current choice.
    let openplanet: HubOpenplanet?
    /// Short names of what the install adds to the base game, such as "CoreMod 1.0.12".
    let includes: [String]
    let locations: HubLocations?
    let sessionActive: Bool
    let state: HubInstallationState
    let apps: HubApps
    /// What an uninstall would remove, as reported by the backend; absent from older backends.
    let removal: HubRemoval?
    let actions: [HubAction]
    /// Defaults the game starts with; nil when the backend reports none for this title.
    let launchOptions: HubLaunchOptions?
    /// Names of the installed apps; nil when the backend reports none (apps missing or older backend).
    let appNames: HubAppNames?

    private enum CodingKeys: String, CodingKey {
        case id, name, shortName, status, releaseDate, notes, link, cdKeyHelp, installerNote, engine, kind, icon, iconSource, error
        case launcher, installNotice, openplanet
        case requiresSerial, sourceSize, trackPack, includes, locations, sessionActive, state, apps, removal, actions, launchOptions, appNames
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        name = (try? c.decodeIfPresent(String.self, forKey: .name)) ?? id
        shortName = try? c.decodeIfPresent(String.self, forKey: .shortName)
        status = (try? c.decodeIfPresent(TitleStatus.self, forKey: .status)) ?? .unknown("")
        releaseDate = try? c.decodeIfPresent(String.self, forKey: .releaseDate)
        notes = (try? c.decodeIfPresent(String.self, forKey: .notes)) ?? ""
        link = (try? c.decodeIfPresent(HubLink.self, forKey: .link)) ?? nil
        cdKeyHelp = (try? c.decodeIfPresent(String.self, forKey: .cdKeyHelp)).flatMap { $0 }
            .flatMap(URL.init(string:)).flatMap { $0.scheme == "https" ? $0 : nil }
        installerNote = (try? c.decodeIfPresent(String.self, forKey: .installerNote)).flatMap { $0 }
            .flatMap { $0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? nil : $0 }
        launcher = (try? c.decodeIfPresent(HubLauncher.self, forKey: .launcher)) ?? nil
        installNotice = (try? c.decodeIfPresent(HubInstallNotice.self, forKey: .installNotice)) ?? nil
        openplanet = (try? c.decodeIfPresent(HubOpenplanet.self, forKey: .openplanet)) ?? nil
        engine = try? c.decodeIfPresent(String.self, forKey: .engine)
        kind = try? c.decodeIfPresent(InstallerKind.self, forKey: .kind)
        icon = try? c.decodeIfPresent(String.self, forKey: .icon)
        iconSource = try? c.decodeIfPresent(IconSource.self, forKey: .iconSource)
        error = try? c.decodeIfPresent(String.self, forKey: .error)
        requiresSerial = try? c.decodeIfPresent(Bool.self, forKey: .requiresSerial)
        sourceSize = try? c.decodeIfPresent(Int64.self, forKey: .sourceSize)
        trackPack = (try? c.decodeIfPresent(HubTrackPack.self, forKey: .trackPack)) ?? nil
        includes = ((try? c.decodeIfPresent([String].self, forKey: .includes)) ?? nil) ?? []
        locations = try? c.decodeIfPresent(HubLocations.self, forKey: .locations)
        sessionActive = (try? c.decodeIfPresent(Bool.self, forKey: .sessionActive)) ?? false
        state = (try? c.decodeIfPresent(HubInstallationState.self, forKey: .state)) ?? .empty
        apps = (try? c.decodeIfPresent(HubApps.self, forKey: .apps)) ?? HubApps(game: "")
        removal = (try? c.decodeIfPresent(HubRemoval.self, forKey: .removal)) ?? nil
        actions = c.lossyArray(HubAction.self, forKey: .actions)
        launchOptions = (try? c.decodeIfPresent(HubLaunchOptions.self, forKey: .launchOptions)) ?? nil
        appNames = (try? c.decodeIfPresent(HubAppNames.self, forKey: .appNames)) ?? nil
    }

    init(id: String, name: String, shortName: String? = nil, status: TitleStatus = .supported,
         releaseDate: String? = nil, notes: String = "", link: HubLink? = nil, cdKeyHelp: URL? = nil,
         installerNote: String? = nil, launcher: HubLauncher? = nil,
         installNotice: HubInstallNotice? = nil, openplanet: HubOpenplanet? = nil,
         engine: String? = nil, kind: InstallerKind? = nil, icon: String? = nil,
         iconSource: IconSource? = nil, error: String? = nil, requiresSerial: Bool? = nil,
         sourceSize: Int64? = nil, trackPack: HubTrackPack? = nil, includes: [String] = [],
         locations: HubLocations? = nil,
         sessionActive: Bool = false,
         state: HubInstallationState = .empty, apps: HubApps = HubApps(game: ""),
         removal: HubRemoval? = nil, actions: [HubAction] = [], launchOptions: HubLaunchOptions? = nil,
         appNames: HubAppNames? = nil) {
        self.id = id; self.name = name; self.shortName = shortName; self.status = status
        self.releaseDate = releaseDate; self.notes = notes; self.link = link; self.cdKeyHelp = cdKeyHelp; self.installerNote = installerNote; self.launcher = launcher
        self.installNotice = installNotice; self.openplanet = openplanet; self.engine = engine; self.kind = kind; self.icon = icon
        self.iconSource = iconSource; self.error = error; self.requiresSerial = requiresSerial
        self.sourceSize = sourceSize; self.trackPack = trackPack; self.includes = includes; self.locations = locations; self.sessionActive = sessionActive
        self.state = state; self.apps = apps; self.removal = removal; self.actions = actions
        self.launchOptions = launchOptions
        self.appNames = appNames
    }

    /// Why the app cannot be renamed now, else nil. The app would be replaced while running.
    var renameAppsLock: String? {
        guard let appNames else { return nil }
        if sessionActive { return String(localized: "Quit the game to rename its app.") }
        if !appNames.editable { return appNames.reason ?? String(localized: "The app cannot be renamed now.") }
        return nil
    }
}

/// One path an uninstall removes. Swift only displays it; the backend computes and checks it.
struct HubRemovalItem: Decodable, Equatable {
    let kind: String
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
    let root: String?
    let prefix: String?
    let gameDir: String?
    let userdata: String?
    let logs: String?

    init(root: String? = nil, prefix: String? = nil, gameDir: String? = nil,
         userdata: String? = nil, logs: String? = nil) {
        self.root = root; self.prefix = prefix; self.gameDir = gameDir
        self.userdata = userdata; self.logs = logs
    }

    private enum CodingKeys: String, CodingKey { case root, prefix, gameDir, userdata, logs }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        root = try? c.decodeIfPresent(String.self, forKey: .root)
        prefix = try? c.decodeIfPresent(String.self, forKey: .prefix)
        gameDir = try? c.decodeIfPresent(String.self, forKey: .gameDir)
        userdata = try? c.decodeIfPresent(String.self, forKey: .userdata)
        logs = try? c.decodeIfPresent(String.self, forKey: .logs)
    }
}

struct HubProbe: Decodable, Equatable {
    let ready: Bool
    let note: String?

    init(ready: Bool, note: String? = nil) {
        self.ready = ready
        self.note = note
    }

    private enum CodingKeys: String, CodingKey { case ready, note }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ready = (try? c.decodeIfPresent(Bool.self, forKey: .ready)) ?? false
        note = try? c.decodeIfPresent(String.self, forKey: .note)
    }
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

    init() {}

    private enum CodingKeys: String, CodingKey {
        case runtime, prefix, directx, renderer, game, gameApp, cdKey, connect, openplanet
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        runtime = try? c.decodeIfPresent(HubProbe.self, forKey: .runtime)
        prefix = try? c.decodeIfPresent(HubProbe.self, forKey: .prefix)
        directx = try? c.decodeIfPresent(HubProbe.self, forKey: .directx)
        renderer = try? c.decodeIfPresent(HubProbe.self, forKey: .renderer)
        game = try? c.decodeIfPresent(HubProbe.self, forKey: .game)
        gameApp = try? c.decodeIfPresent(HubProbe.self, forKey: .gameApp)
        cdKey = try? c.decodeIfPresent(HubProbe.self, forKey: .cdKey)
        connect = try? c.decodeIfPresent(HubProbe.self, forKey: .connect)
        openplanet = try? c.decodeIfPresent(HubProbe.self, forKey: .openplanet)
    }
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
    /// Installing the runtime is slow either way, so the user picks download or build first.
    /// The backend decides which actions ask (`runtimeChoice`).
    func needsRuntimeChoice(for action: HubAction) -> Bool {
        action.runtimeChoice
    }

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
        switch status {
        case .supported, .provisional: nil
        case .unsupported, .unknown:
            String(localized: """
            Please don't open an issue just to say this title doesn't work. \
            Issues and pull requests that help it run, or that bring in a proper runtime for it, are welcome.
            """)
        }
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

    init(game: String) {
        self.game = game
    }

    private enum CodingKeys: String, CodingKey { case game }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        game = (try? c.decodeIfPresent(String.self, forKey: .game)) ?? ""
    }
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
    let primary: Bool
    let kind: ActionKind
    /// The hub asks where the runtime comes from before running it (`--runtime`).
    let runtimeChoice: Bool
    /// The hub offers "Also install Openplanet" before running it (`--openplanet`).
    let openplanetChoice: Bool

    init(id: String, label: String, primary: Bool = false, kind: ActionKind, runtimeChoice: Bool = false,
         openplanetChoice: Bool = false) {
        self.id = id
        self.label = label
        self.primary = primary
        self.kind = kind
        self.runtimeChoice = runtimeChoice
        self.openplanetChoice = openplanetChoice
    }

    private enum CodingKeys: String, CodingKey { case id, label, primary, kind, runtimeChoice, openplanetChoice }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        label = (try? c.decodeIfPresent(String.self, forKey: .label)) ?? id
        primary = (try? c.decodeIfPresent(Bool.self, forKey: .primary)) ?? false
        kind = (try? c.decodeIfPresent(ActionKind.self, forKey: .kind)) ?? .unknown("")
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
    /// uninstall); otherwise the backend's primary (or first) action.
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

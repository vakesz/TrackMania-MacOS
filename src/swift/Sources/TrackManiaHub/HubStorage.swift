import Foundation

// MARK: Storage

/// One download or runtime the backend lists. Swift only displays it; the backend deletes.

struct HubStorageEntry: Decodable, Equatable {
    /// Display name: a download's label or a runtime's version.
    let name: String
    /// Nil when the backend could not measure it.
    var bytes: Int64?
}

extension HubStorageEntry {
    private enum CodingKeys: String, CodingKey { case label, version, bytes }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let label = try? c.decodeIfPresent(String.self, forKey: .label)
        let version = try? c.decodeIfPresent(String.self, forKey: .version)
        guard let name = label ?? version else {
            throw DecodingError.keyNotFound(
                CodingKeys.label, .init(codingPath: c.codingPath, debugDescription: "no label or version"))
        }
        self.name = name
        bytes = (try? c.decodeIfPresent(Int64.self, forKey: .bytes)) ?? nil
    }
}

struct HubStorageDownloads: Decodable, Equatable {
    let bytes: Int64?
    let items: [HubStorageEntry]

    private enum CodingKeys: String, CodingKey { case bytes, items }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        bytes = try? c.decodeIfPresent(Int64.self, forKey: .bytes)
        items = c.lossyArray(HubStorageEntry.self, forKey: .items)
    }
}

struct HubStorageRuntimes: Decodable, Equatable {
    var current = ""
    /// Only the runtimes that can be removed.
    var items: [HubStorageEntry] = []
    /// Why nothing can be removed right now.
    var blocked: String?

    /// Removing is offered only when something can go and nothing blocks it.
    var canRemove: Bool { !items.isEmpty && blocked == nil }

    /// Nil when any removable runtime could not be measured.
    var removableBytes: Int64? {
        let sizes = items.map(\.bytes)
        return sizes.contains(where: { $0 == nil }) ? nil : sizes.reduce(0) { $0 + ($1 ?? 0) }
    }
}

extension HubStorageRuntimes {
    private enum CodingKeys: String, CodingKey { case current, items, blocked }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        current = (try? c.decodeIfPresent(String.self, forKey: .current)) ?? ""
        items = c.lossyArray(HubStorageEntry.self, forKey: .items)
        blocked = try? c.decodeIfPresent(String.self, forKey: .blocked)
    }
}

struct HubStorageLogs: Decodable, Equatable {
    var bytes: Int64?
}

/// Disk use the backend reports for the Storage settings. Every field is optional so a bad
/// one costs only itself.
struct HubStorage: Decodable, Equatable {
    var downloads: HubStorageDownloads?
    var runtimes: HubStorageRuntimes?
    var logs: HubStorageLogs?
    var error: String?

    /// "Size unknown" for a size the backend could not measure.
    static func sizeText(_ bytes: Int64?) -> String {
        guard let bytes else { return String(localized: "Size unknown") }
        return ByteCountFormatter.string(fromByteCount: bytes, countStyle: .file)
    }
}

extension HubStorage {
    private enum CodingKeys: String, CodingKey { case downloads, runtimes, logs, error }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        downloads = try? c.decodeIfPresent(HubStorageDownloads.self, forKey: .downloads)
        runtimes = try? c.decodeIfPresent(HubStorageRuntimes.self, forKey: .runtimes)
        logs = try? c.decodeIfPresent(HubStorageLogs.self, forKey: .logs)
        error = try? c.decodeIfPresent(String.self, forKey: .error)
    }
}

/// The base name of a title's installed Game app, as the backend reports it. Changed only through
/// `hub run TITLE rename-apps`; the backend validates names.
struct HubAppNames: Decodable, Equatable {
    /// The current base name: the game app is "<name>.app".
    let name: String
    /// The registry's base name, which Reset restores.
    let defaultName: String
    var custom = false
    var editable = true
    var reason: String?
}

extension HubAppNames {
    private enum CodingKeys: String, CodingKey {
        case name, defaultName = "default", custom, editable, reason
    }

    /// Throws (so the title reports no names) when a name is unreadable; the rest is unaffected.
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        name = try c.decode(String.self, forKey: .name)
        defaultName = try c.decode(String.self, forKey: .defaultName)
        custom = (try? c.decodeIfPresent(Bool.self, forKey: .custom)) ?? false
        editable = (try? c.decodeIfPresent(Bool.self, forKey: .editable)) ?? false
        reason = try? c.decodeIfPresent(String.self, forKey: .reason)
    }
}

/// What the game starts with, as the backend reports it. Changed only through
/// `hub run TITLE set-defaults`.
struct HubLaunchOptions: Decodable, Equatable {
    static let fullscreen = "fullscreen"
    /// The value of a display preset that leaves the game's own setting.
    static let gameSetting = "game"
    static let resolutions = ["game", "native", "retina"]
    static let frameRates = ["game", "display", "60", "unlimited"]

    /// "fullscreen" or "<W>x<H>".
    var windowSize = HubLaunchOptions.fullscreen
    var audio = true
    var x87 = true
    var renderer = "d9vk"
    /// "game", "native" or "retina": the full-screen resolution preset.
    var resolution = HubLaunchOptions.gameSetting
    /// "game", "display", "60" or "unlimited": the frame rate preset.
    var frameRate = HubLaunchOptions.gameSetting
    var editable = true
    var reason: String?
    /// The backend can change this title's resolution (its settings file is one it understands).
    var resolutionSupported = true
    /// The installed apps apply the resolution and frame rate; older apps need an update first.
    var presetsReady = true

    var isFullscreen: Bool { windowSize == Self.fullscreen }

    /// The backend gives editable options a reason only when a recorded value is not valid.
    var needsRepair: Bool { editable && reason != nil }

    /// The resolution the next start uses: the preset only in full screen, on a title and apps that apply it.
    var effectiveResolution: String {
        isFullscreen && resolutionSupported && presetsReady ? resolution : Self.gameSetting
    }

    /// The frame rate the next start uses: the preset only with apps that apply it and the D9VK renderer.
    var effectiveFrameRate: String {
        presetsReady && renderer == "d9vk" ? frameRate : Self.gameSetting
    }

    static func parseSize(_ text: String) -> (width: Int, height: Int)? {
        let parts = text.split(separator: "x", omittingEmptySubsequences: false)
        guard parts.count == 2, let width = Int(parts[0]), let height = Int(parts[1]),
              width > 0, height > 0 else { return nil }
        return (width, height)
    }
}

extension HubLaunchOptions {
    private enum CodingKeys: String, CodingKey {
        case windowSize, audio, x87, renderer, resolution, frameRate, editable, reason, resolutionSupported,
             presetsReady
    }

    /// Throws (so the title reports no options) when a value the controls need is unreadable;
    /// the rest of the snapshot is unaffected.
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        windowSize = try c.decode(String.self, forKey: .windowSize)
        audio = try Self.onOff(c, .audio)
        x87 = try Self.onOff(c, .x87)
        renderer = (try? c.decodeIfPresent(String.self, forKey: .renderer)) ?? ""
        resolution = try Self.choice(c, .resolution, Self.resolutions)
        frameRate = try Self.choice(c, .frameRate, Self.frameRates)
        editable = (try? c.decodeIfPresent(Bool.self, forKey: .editable)) ?? false
        reason = try? c.decodeIfPresent(String.self, forKey: .reason)
        resolutionSupported = (try? c.decodeIfPresent(Bool.self, forKey: .resolutionSupported)) ?? false
        presetsReady = (try? c.decodeIfPresent(Bool.self, forKey: .presetsReady)) ?? false
    }

    /// A preset value: "game" when the backend leaves it out, an error when it is not one of `allowed`.
    private static func choice(_ c: KeyedDecodingContainer<CodingKeys>, _ key: CodingKeys,
                               _ allowed: [String]) throws -> String {
        guard let value = try c.decodeIfPresent(String.self, forKey: key) else { return gameSetting }
        guard allowed.contains(value) else {
            throw DecodingError.dataCorruptedError(forKey: key, in: c, debugDescription: "unknown preset")
        }
        return value
    }

    private static func onOff(_ c: KeyedDecodingContainer<CodingKeys>, _ key: CodingKeys) throws -> Bool {
        switch try c.decode(String.self, forKey: key) {
        case "on": return true
        case "off": return false
        default:
            throw DecodingError.dataCorruptedError(forKey: key, in: c, debugDescription: "expected on or off")
        }
    }
}

/// The edit state of the Game defaults controls, kept apart from the view so the rules are testable.
struct GameDefaultsDraft: Equatable {
    var fullscreen: Bool
    var width: String
    var height: String
    var audio: Bool
    var x87: Bool
    var resolution: String
    var frameRate: String

    init(_ options: HubLaunchOptions) {
        fullscreen = options.isFullscreen
        let size = HubLaunchOptions.parseSize(options.windowSize)
        width = size.map { String($0.width) } ?? ""
        height = size.map { String($0.height) } ?? ""
        audio = options.audio
        x87 = options.x87
        resolution = options.resolution
        frameRate = options.frameRate
    }

    /// The `--window-size` value, or nil while Window is chosen and the fields are not positive integers.
    var windowSize: String? {
        if fullscreen { return HubLaunchOptions.fullscreen }
        guard let size = HubLaunchOptions.parseSize("\(width.trimmed)x\(height.trimmed)") else { return nil }
        return "\(size.width)x\(size.height)"
    }

    var isValid: Bool { windowSize != nil }

    /// Only the values that differ from `options`; empty when nothing changed or the size is invalid.
    /// An invalid recorded value is reported as its default, so while one is (`needsRepair`), every
    /// value the title supports is sent, to replace it.
    func changes(from options: HubLaunchOptions) -> GameDefaultsChanges {
        guard let windowSize else { return GameDefaultsChanges() }
        let repair = options.needsRepair
        let resolutionApplies = options.presetsReady && options.resolutionSupported
        let frameRateApplies = SettingsGate.frameRateLock(options) == nil
        return GameDefaultsChanges(
            windowSize: repair || windowSize != options.windowSize ? windowSize : nil,
            audio: repair || audio != options.audio ? audio : nil,
            x87: repair || x87 != options.x87 ? x87 : nil,
            resolution: (repair && resolutionApplies) || resolution != options.resolution ? resolution : nil,
            frameRate: (repair && frameRateApplies) || frameRate != options.frameRate ? frameRate : nil)
    }
}

private extension String {
    var trimmed: String { trimmingCharacters(in: .whitespaces) }
}

struct GameDefaultsChanges: Equatable {
    var windowSize: String?
    var audio: Bool?
    var x87: Bool?
    var resolution: String?
    var frameRate: String?

    var isEmpty: Bool {
        windowSize == nil && audio == nil && x87 == nil && resolution == nil && frameRate == nil
    }
}

/// When the Settings controls must be disabled; the view only reads these.
enum SettingsGate {
    /// Why the Game defaults of `title` cannot be changed now, or nil when they can.
    static func gameDefaultsLock(_ options: HubLaunchOptions, sessionActive: Bool) -> String? {
        if sessionActive { return String(localized: "Quit the game to change its defaults.") }
        if !options.editable {
            return options.reason ?? String(localized: "These defaults cannot be changed now.")
        }
        return nil
    }

    /// Why the resolution and frame rate cannot be changed for `options`, or nil when they can.
    static func presetsLock(_ options: HubLaunchOptions) -> String? {
        options.presetsReady ? nil : String(localized: "Update the game's apps to use these settings.")
    }

    /// Why the frame rate does not apply, or nil when it does.
    static func frameRateLock(_ options: HubLaunchOptions) -> String? {
        presetsLock(options) ?? (options.renderer == "d9vk" ? nil
            : String(localized: "The frame rate applies only with the D9VK renderer."))
    }

    static func canApply(_ draft: GameDefaultsDraft, options: HubLaunchOptions, sessionActive: Bool,
                         busy: Bool) -> Bool {
        !busy && gameDefaultsLock(options, sessionActive: sessionActive) == nil
            && !draft.changes(from: options).isEmpty
    }

    static func canRemoveRuntimes(_ runtimes: HubStorageRuntimes?, busy: Bool) -> Bool {
        !busy && runtimes?.canRemove == true
    }

    static func canClearDownloads(_ downloads: HubStorageDownloads?, busy: Bool) -> Bool {
        !busy && downloads != nil
    }

    static func canClearLogs(_ logs: HubStorageLogs?, busy: Bool) -> Bool {
        !busy && logs != nil
    }
}

extension HubSnapshot {
    /// Installed titles that report launch options, for the Game defaults picker.
    var gameDefaultTitles: [HubTitle] {
        titles.sidebarOrder.filter { $0.isInstalled && $0.launchOptions != nil }
    }

    /// Titles that can write a diagnostics report.
    var diagnosticsTitles: [HubTitle] {
        titles.sidebarOrder.filter { $0.diagnosticsAction != nil }
    }
}

extension HubTitle {
    var diagnosticsAction: HubAction? { actions.first { $0.id == "diagnostics" } }
}

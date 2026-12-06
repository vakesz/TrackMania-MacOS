import CryptoKit
import Foundation

/// What the install sheet hands back. `runtime` and `openplanet` matter only for the actions the
/// backend flagged with `runtimeChoice` and `openplanetChoice`.
struct InstallChoices: Equatable {
    var runtime: RuntimeSource? = .download
    var openplanet = true
}

/// Which install notices the player has read. A notice is remembered per title and text, so a
/// changed text is shown again.
enum InstallNotices {
    static func key(titleID: String, text: String) -> String {
        let digest = SHA256.hash(data: Data(text.utf8)).map { String(format: "%02x", $0) }.joined()
        return "\(titleID):\(digest)"
    }

    static func isAcknowledged(_ title: HubTitle, defaults: UserDefaults) -> Bool {
        guard let notice = title.installNotice else { return true }
        let stored = defaults.stringArray(forKey: HubDefaults.acknowledgedInstallNotices) ?? []
        return stored.contains(key(titleID: title.id, text: notice.text))
    }

    static func needsAcknowledgement(_ title: HubTitle, defaults: UserDefaults) -> Bool {
        title.installNotice != nil && !isAcknowledged(title, defaults: defaults)
    }

    static func acknowledge(_ title: HubTitle, defaults: UserDefaults) {
        guard let notice = title.installNotice, !isAcknowledged(title, defaults: defaults) else { return }
        var stored = defaults.stringArray(forKey: HubDefaults.acknowledgedInstallNotices) ?? []
        stored.append(key(titleID: title.id, text: notice.text))
        defaults.set(stored, forKey: HubDefaults.acknowledgedInstallNotices)
    }
}

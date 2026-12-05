import Foundation
import GameController

/// The game controllers macOS sees, kept current as they connect and disconnect. Read-only:
/// whether Wine passes them on to the game is the backend's concern (issue #33).
@MainActor
final class ControllerMonitor: ObservableObject {
    static let shared = ControllerMonitor()

    @Published private(set) var names: [String] = []

    private init() {
        refresh()
        let center = NotificationCenter.default
        for name in [Notification.Name.GCControllerDidConnect, .GCControllerDidDisconnect] {
            center.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in
                MainActor.assumeIsolated { self?.refresh() }
            }
        }
    }

    private func refresh() {
        names = GCController.controllers().map { $0.vendorName ?? String(localized: "Controller") }
    }
}

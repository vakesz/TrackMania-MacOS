import AppKit

// MARK: Refreshing after the CD key is registered

extension HubViewModel {
    /// Whether becoming active should reload the snapshot: never during work, never twice in a burst.
    static func shouldRefreshOnActivation(busy: Bool, reloading: Bool, lastReload: ContinuousClock.Instant?,
                                          now: ContinuousClock.Instant, debounce: Duration) -> Bool {
        if busy || reloading { return false }
        guard let lastReload else { return true }
        return now - lastReload >= debounce
    }

    /// True while the title is listed and still waits for its CD key.
    static func keyPending(in snapshot: HubSnapshot?, titleID: String) -> Bool {
        guard let title = snapshot?.titles.first(where: { $0.id == titleID }) else { return false }
        return title.needsCDKey || title.showsRegisterKey
    }

    /// The game's launcher may have registered a key while another app was in front.
    func hubDidBecomeActive() {
        let busy = runningAction != nil || migrating
        guard Self.shouldRefreshOnActivation(busy: busy, reloading: reloading, lastReload: lastReloadAt,
                                             now: .now, debounce: activationDebounce) else { return }
        reload(clearMessage: false)
    }

    /// Polls the snapshot until the title's key is registered, the title is gone, something else
    /// starts, a reload fails or the timeout passes. A new watch replaces the previous one.
    func watchForCDKey(titleID: String) {
        keyWatchTask?.cancel()
        let interval = keyPollInterval
        let deadline = ContinuousClock.now + keyPollTimeout
        keyWatchTask = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(for: interval)
                guard let self, !Task.isCancelled, ContinuousClock.now < deadline,
                      runningAction == nil, !migrating else { return }
                guard await reloadForKeyWatch() else { return }
                if !Self.keyPending(in: snapshot, titleID: titleID) { return }
            }
        }
    }

    func stopWatchingCDKey() {
        keyWatchTask?.cancel()
        keyWatchTask = nil
    }

    /// One snapshot at a time: waits for the reload it started. False when it failed.
    private func reloadForKeyWatch() async -> Bool {
        if let keyWatchReload { return await keyWatchReload() }
        reload(clearMessage: false)
        await reloadTask?.value
        return !lastReloadFailed
    }
}

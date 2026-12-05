import SwiftUI

struct HubRootView: View {
    @ObservedObject var model: HubViewModel
    @ObservedObject var updates: UpdateChecker
    @Binding var showWelcome: Bool
    @AppStorage(HubDefaults.checkForUpdates) private var checkForUpdates = true
    @AppStorage(HubDefaults.didShowWelcome) private var didShowWelcome = false

    var body: some View {
        Group {
            if let snapshot = model.snapshot {
                if let migration = snapshot.migration, migration.waiting || model.migrating {
                    MigrationView(model: model, migration: migration)
                } else if snapshot.titles.isEmpty {
                    ContentUnavailableView {
                        Label("No titles available", systemImage: "exclamationmark.triangle")
                    } description: {
                        Text(snapshot.error ?? String(localized: "The title registry did not provide any games."))
                    } actions: {
                        Button("Reload Titles", systemImage: "arrow.clockwise") {
                            model.reload()
                        }
                    }
                } else {
                    NavigationSplitView {
                        HubSidebar(model: model, updates: updates, titles: snapshot.titles)
                    } detail: {
                        if let title = selectedTitle(in: snapshot) {
                            TitleDetailView(title: title, model: model)
                        } else {
                            ContentUnavailableView("Choose a title", systemImage: "gamecontroller")
                        }
                    }
                }
            } else if let message = model.message {
                ContentUnavailableView("TrackMania Mac needs attention", systemImage: "exclamationmark.triangle",
                                       description: Text(message))
            } else {
                ProgressView("Loading installed-title state…")
            }
        }
        .task {
            model.reload()
            if !didShowWelcome { showWelcome = true }
        }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            model.hubDidBecomeActive()
        }
        .task(id: model.snapshot?.hubVersion) {
            updates.checkIfNeeded(currentVersion: UpdateChecker.bundleVersion ?? model.snapshot?.hubVersion,
                                  enabled: checkForUpdates)
        }
        .sheet(isPresented: $showWelcome, onDismiss: { didShowWelcome = true }, content: {
            WelcomeView { showWelcome = false }
        })
    }

    private func selectedTitle(in snapshot: HubSnapshot) -> HubTitle? {
        snapshot.titles.first(where: { $0.id == model.selectedTitleID }) ?? snapshot.titles.defaultSelection
    }
}

struct HubSidebar: View {
    static let minimumWidth: CGFloat = 250

    @ObservedObject var model: HubViewModel
    @ObservedObject var updates: UpdateChecker
    let titles: [HubTitle]
    @AppStorage(HubDefaults.dismissedUpdate) private var dismissedUpdate = ""

    var body: some View {
        let sections = titles.sidebarSections
        List(selection: $model.selectedTitleID) {
            if !sections.installed.isEmpty {
                Section("Installed") { rows(sections.installed) }
            }
            if !sections.available.isEmpty {
                Section("Available") { rows(sections.available) }
            }
            if !sections.unsupported.isEmpty {
                Section("Not yet supported") { rows(sections.unsupported, showsSupportChip: false) }
            }
        }
        .listStyle(.sidebar)
        .safeAreaInset(edge: .bottom, spacing: 0) {
            // A new release is news about the app, not about one title, so it sits under the list.
            if let info = updates.available, info.tag != dismissedUpdate {
                UpdateBanner(info: info) { dismissedUpdate = info.tag }
                    .padding(HubSpacing.small)
            }
        }
        .navigationSplitViewColumnWidth(min: HubSidebar.minimumWidth, ideal: 300, max: 380)
    }

    private func rows(_ titles: [HubTitle], showsSupportChip: Bool = true) -> some View {
        ForEach(titles) { title in
            Group {
                if model.isRunning(title) {
                    RunningTitleRow(title: title, activity: model.activity, showsSupportChip: showsSupportChip)
                } else {
                    TitleListRow(title: title, showsSupportChip: showsSupportChip)
                }
            }
            .contextMenu { TitleContextMenu(title: title, model: model) }
        }
    }
}

/// The right-click menu of a sidebar row: the title's everyday actions, as in the detail page.
private struct TitleContextMenu: View {
    let title: HubTitle
    @ObservedObject var model: HubViewModel

    var body: some View {
        if title.primaryControl == .play {
            Button("Play") { model.openApp(at: title.apps.game, for: title) }
                .disabled(model.runningAction != nil || !title.playEnabled
                    || model.pendingOpens.contains(title.apps.game))
        }
        if let location = title.installLocationPath, FileManager.default.fileExists(atPath: location) {
            Button("Show in Finder") { model.reveal(path: location) }
        }
    }
}

/// Only the running title's row follows the run's progress, so other rows and the sidebar
/// itself are not invalidated by output batches.
private struct RunningTitleRow: View {
    let title: HubTitle
    @ObservedObject var activity: InstallerActivity
    var showsSupportChip = true

    var body: some View {
        TitleListRow(title: title, isRunning: true, fraction: activity.progress.fraction,
                     showsSupportChip: showsSupportChip)
    }
}

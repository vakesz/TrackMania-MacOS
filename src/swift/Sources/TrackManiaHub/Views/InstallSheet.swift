import SwiftUI

/// What the install sheet shows for one install action. Pure, so tests can check it.
struct InstallSheetContent: Equatable {
    let heading: String
    let notice: HubInstallNotice?
    let asksRuntime: Bool
    let asksOpenplanet: Bool
    let confirmLabel: String
    let initial: InstallChoices

    init(action: HubAction, title: HubTitle, noticeDue: Bool) {
        heading = "\(action.label) \(title.name)"
        notice = noticeDue ? title.installNotice : nil
        asksRuntime = action.runtimeChoice
        asksOpenplanet = action.openplanetChoice
        confirmLabel = action.label
        initial = InstallChoices(runtime: action.runtimeChoice ? .download : nil,
                                 openplanet: title.openplanet?.enabled ?? true)
    }
}

/// One sheet before an install runs: the sign-in notice, where the runtime comes from, and
/// whether to add Openplanet. Cancel starts nothing and remembers nothing.
struct InstallSheet: View {
    let content: InstallSheetContent
    let onInstall: (InstallChoices) -> Void
    let onCancel: () -> Void
    @State private var choices: InstallChoices

    init(content: InstallSheetContent, onInstall: @escaping (InstallChoices) -> Void,
         onCancel: @escaping () -> Void) {
        self.content = content
        self.onInstall = onInstall
        self.onCancel = onCancel
        _choices = State(initialValue: content.initial)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text(content.heading).font(.headline)
            if let notice = content.notice {
                VStack(alignment: .leading, spacing: 6) {
                    Text(notice.text).fixedSize(horizontal: false, vertical: true)
                    if let url = notice.destination {
                        Link("Learn more", destination: url)
                    }
                }
            }
            if content.asksRuntime { runtimeSection }
            if content.asksOpenplanet {
                Toggle("Also install Openplanet", isOn: $choices.openplanet)
            }
            HStack {
                Spacer()
                Button("Cancel", role: .cancel, action: onCancel)
                    .keyboardShortcut(.cancelAction)
                Button(content.confirmLabel) { onInstall(choices) }
                    .keyboardShortcut(.defaultAction)
            }
        }
        .padding(20)
        .frame(width: 440)
    }

    private var runtimeSection: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text("Wine runtime").font(.subheadline.weight(.semibold))
            Picker("Wine runtime", selection: $choices.runtime) {
                Text("Download prebuilt (recommended)").tag(RuntimeSource?.some(.download))
                Text("Build from source").tag(RuntimeSource?.some(.build))
            }
            .pickerStyle(.radioGroup)
            .labelsHidden()
            Text("Downloading fetches the verified runtime for this release and takes a few minutes. "
                + "Building from source clones this hub's exact source and the pinned upstream projects, "
                + "then compiles them; it needs Xcode, Rosetta 2 and Homebrew, can take hours, "
                + "and removes its build files when it succeeds.")
                .font(.callout).foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
        }
    }
}

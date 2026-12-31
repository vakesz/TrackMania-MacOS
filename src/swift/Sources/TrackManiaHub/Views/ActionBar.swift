import SwiftUI

struct ActionBar: View {
    let title: HubTitle
    @ObservedObject var model: HubViewModel

    var body: some View {
        VStack(alignment: .leading, spacing: HubSpacing.xSmall) {
            controls
            if title.needsCDKey {
                cdKeyNotice
            } else if title.showsRegisterKey {
                Text(HubUIText.registerKeyNote).font(.callout).foregroundStyle(.secondary)
            } else if title.closeConnectAction != nil {
                connectNotice
            }
        }
    }

    @ViewBuilder
    private var controls: some View {
        HStack(spacing: HubSpacing.xSmall) {
            switch title.primaryControl {
            case .play:
                Button {
                    model.perform(.play, for: title)
                } label: {
                    Label("Play", systemImage: "play.fill")
                }
                .buttonStyle(.borderedProminent)
                .controlSize(.large)
                .disabled(!model.isEnabled(.play, for: title))
                .help(HubViewModel.help(.play, for: title) ?? "")
            case let .action(action):
                Button {
                    model.perform(.action(action), for: title)
                } label: {
                    Label(action.label, systemImage: Self.icon(for: action))
                }
                .buttonStyle(.borderedProminent)
                .controlSize(.large)
                .disabled(!model.isEnabled(.action(action), for: title))
            case nil:
                EmptyView()
            }

            if let command = title.launcherCommand {
                // The game's launcher either way; while the key is missing the label says what to do there.
                Button(command.label(for: title)) { model.perform(command, for: title) }
                    .buttonStyle(.bordered)
                    .controlSize(.large)
                    .disabled(!model.isEnabled(command, for: title))
            }

            moreMenu
            Spacer(minLength: 0)
        }
    }

    private var connectNotice: some View {
        HStack(spacing: HubSpacing.xSmall) {
            Label(HubUIText.connectRunning, systemImage: "bag.fill")
                .foregroundStyle(.secondary)
            Button("Close…") { model.requestCloseConnect(for: title) }
                .buttonStyle(.link)
                .disabled(model.isBusy)
                .accessibilityLabel(HubUIText.closeConnect)
        }
        .font(.callout)
    }

    private var cdKeyNotice: some View {
        HStack(spacing: HubSpacing.xSmall) {
            Label(HubUIText.cdKeyRequired, systemImage: "key.fill")
                .foregroundStyle(.orange)
            if let help = title.cdKeyHelp {
                Link(HubUIText.cdKeyHelpLink, destination: help)
            }
        }
        .font(.callout)
    }

    private var moreMenu: some View {
        Menu {
            TitleCommandItems(title: title, groups: model.menu(for: title).moreGroups, model: model)
        } label: {
            Image(systemName: "ellipsis")
        }
        .menuStyle(.button)
        .buttonStyle(.bordered)
        .controlSize(.large)
        .menuIndicator(.hidden)
        .fixedSize()
        .accessibilityLabel("More actions")
        .help("More actions")
    }

    static func icon(for action: HubAction) -> String {
        switch action.kind {
        case .install: "arrow.down.to.line"
        case .import: "tray.and.arrow.down"
        case .apps: "macwindow.badge.plus"
        case .verify: "checkmark.shield"
        case .maintenance: "wrench.and.screwdriver"
        case .destructive: "trash"
        case .unknown: "wrench.and.screwdriver"
        }
    }
}

import SwiftUI

struct TitleDetailView: View {
    let title: HubTitle
    @ObservedObject var model: HubViewModel

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: HubSpacing.large) {
                HeroHeaderView(title: title) {
                    ActionBar(title: title, model: model)
                }
                // The error is why the primary action is off, so it sits right under it.
                if let error = title.error {
                    Callout(text: error, systemImage: "exclamationmark.triangle.fill", tint: .orange)
                }
                if let run = model.run(for: title) {
                    ActivityCard(run: run, model: model, activity: model.activity)
                }
                if let message = model.message(for: title) {
                    Text(message).font(.callout).foregroundStyle(.secondary)
                }
                if title.showsNotesFirst { about }
                SetupChecklistCard(title: title, isInstalling: model.isRunning(title)).id(title.id)
                if let options = title.launchOptions {
                    GameSettingsCard(options: options, gameControllers: model.snapshot?.controllers)
                }
                DetailsCard(title: title, model: model)
                if !title.showsNotesFirst { about }
            }
            .padding(HubSpacing.xLarge)
            .frame(maxWidth: 780, alignment: .leading)
            .frame(maxWidth: .infinity, alignment: .top)
        }
    }

    /// What to know about the title. An unsupported title shows it under the header, before
    /// anyone installs it; the others keep it below the details.
    @ViewBuilder private var about: some View {
        let destination = title.link?.destination
        if !title.notes.isEmpty || destination != nil || title.contributionNote != nil {
            HubSection("About") {
                VStack(alignment: .leading, spacing: HubSpacing.small) {
                    if !title.notes.isEmpty {
                        Text(title.notes).fixedSize(horizontal: false, vertical: true)
                    }
                    if let link = title.link, let destination {
                        Link(destination: destination) {
                            Label(link.label, systemImage: "arrow.up.right.square")
                        }
                    }
                    if let note = title.contributionNote {
                        if !title.notes.isEmpty || destination != nil { Divider() }
                        Label {
                            Text(note).fixedSize(horizontal: false, vertical: true)
                        } icon: {
                            Image(systemName: "hand.raised").accessibilityHidden(true)
                        }
                        .foregroundStyle(.secondary)
                    }
                }
                .font(.callout)
            }
        }
    }
}

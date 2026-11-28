import SwiftUI

/// The one spacing scale the detail page and the welcome sheet use.
enum HubSpacing {
    static let xxSmall: CGFloat = 4
    static let xSmall: CGFloat = 8
    static let small: CGFloat = 12
    static let medium: CGFloat = 16
    static let large: CGFloat = 24
    static let xLarge: CGFloat = 32
}

/// The grouped box behind the detail sections, the error callout and the update banner.
enum HubSurface {
    static let cornerRadius: CGFloat = 10
    static var shape: RoundedRectangle { RoundedRectangle(cornerRadius: cornerRadius) }
}

extension View {
    /// Rounded grouped surface used by the detail sections.
    func card() -> some View {
        padding(HubSpacing.medium)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(.background.secondary, in: HubSurface.shape)
            .overlay { HubSurface.shape.strokeBorder(.separator.opacity(0.5)) }
    }
}

/// A detail section: its label above one grouped box, as in the system settings.
struct HubSection<Content: View>: View {
    let title: LocalizedStringKey
    @ViewBuilder let content: Content

    init(_ title: LocalizedStringKey, @ViewBuilder content: () -> Content) {
        self.title = title
        self.content = content()
    }

    var body: some View {
        VStack(alignment: .leading, spacing: HubSpacing.xSmall) {
            Text(title)
                .font(.headline)
                .accessibilityAddTraits(.isHeader)
            content.card()
        }
    }
}

/// The hub's own icon, as the Dock shows it.
struct HubIconView: View {
    let size: CGFloat

    var body: some View {
        Image(nsImage: NSApplication.shared.applicationIconImage)
            .resizable()
            .interpolation(.high)
            .frame(width: size, height: size)
            .accessibilityHidden(true)
    }
}

struct Callout: View {
    let text: String
    let systemImage: String
    var tint: Color = .secondary

    var body: some View {
        Label {
            Text(text).fixedSize(horizontal: false, vertical: true)
        } icon: {
            Image(systemName: systemImage).foregroundStyle(tint)
        }
        .font(.callout)
        .padding(HubSpacing.medium)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(tint.opacity(tint == .secondary ? 0.08 : 0.12), in: HubSurface.shape)
        .overlay { HubSurface.shape.strokeBorder(tint.opacity(tint == .secondary ? 0 : 0.35)) }
    }
}

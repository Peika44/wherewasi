import SwiftUI
import WebKit

// One web view per window. Switching to notes and back must not reload a draft.
@MainActor
final class RemotePanel: NSObject, ObservableObject, WKNavigationDelegate, WKUIDelegate {
    let url: URL?
    @Published private(set) var failure: String?
    @Published private(set) var loading = false
    private var current: WKWebView?

    init(address: String? = UserDefaults.standard.string(forKey: "remotePanelURL")) {
        if let address, let target = URL(string: address), target.scheme == "https",
           target.host != nil, target.user == nil, target.password == nil,
           target.query == nil, target.fragment == nil {
            url = target
        } else {
            url = nil
        }
        super.init()
    }

    func browser() -> WKWebView {
        if let current { return current }
        let view = WKWebView(frame: .zero)
        view.navigationDelegate = self
        view.uiDelegate = self
        current = view
        if let url { view.load(URLRequest(url: url)) }
        return view
    }

    func retry() {
        guard let url, let current else { return }
        failure = nil
        current.load(URLRequest(url: url))
    }

    func permits(_ target: URL) -> Bool {
        guard let url else { return false }
        return target.scheme == url.scheme && target.host == url.host &&
            (target.port ?? 443) == (url.port ?? 443) && target.user == nil && target.password == nil
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let target = action.request.url, permits(target), action.targetFrame?.isMainFrame == true else {
            decisionHandler(.cancel)
            return
        }
        decisionHandler(.allow)
    }

    func webView(_ webView: WKWebView, didStartProvisionalNavigation navigation: WKNavigation!) {
        loading = true
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        loading = false
        failure = nil
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        loading = false
        if (error as NSError).code != NSURLErrorCancelled { failure = error.localizedDescription }
    }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        self.webView(webView, didFailProvisionalNavigation: navigation, withError: error)
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        loading = false
        failure = "页面已关闭，请重新连接并核对上次发送结果。"
    }

    // Without a UI delegate WebKit silently cancels the panel's stop confirmation.
    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        guard frame.isMainFrame, let target = frame.request.url, permits(target),
              let window = webView.window else { completionHandler(false); return }
        let alert = NSAlert()
        alert.messageText = "结束远程任务？"
        alert.informativeText = message
        alert.addButton(withTitle: "取消")
        alert.addButton(withTitle: "结束任务")
        alert.beginSheetModal(for: window) { completionHandler($0 == .alertSecondButtonReturn) }
    }
}

private struct PanelBrowser: NSViewRepresentable {
    let panel: RemotePanel
    func makeNSView(context: Context) -> WKWebView { panel.browser() }
    func updateNSView(_ view: WKWebView, context: Context) {}
}

struct RemotePanelView: View {
    @ObservedObject var panel: RemotePanel
    var body: some View {
        VStack(spacing: 0) {
            HStack {
                Label("远程任务", systemImage: "desktopcomputer").font(.headline)
                Text(panel.url?.host ?? "").font(.caption).foregroundColor(muted).lineLimit(1)
                Spacer()
                if panel.loading { ProgressView().controlSize(.small) }
                if let url = panel.url {
                    Link("用浏览器打开", destination: url).font(.callout)
                }
            }.padding(.horizontal, 20).padding(.vertical, 12)
            Divider()
            ZStack {
                PanelBrowser(panel: panel)
                if let error = panel.failure {
                    VStack(spacing: 12) {
                        Text("无法连接到远程面板").font(.headline)
                        Text(error).foregroundColor(muted)
                        Button("重新连接") { panel.retry() }.buttonStyle(.borderedProminent)
                    }.frame(maxWidth: .infinity, maxHeight: .infinity).background(paper)
                }
            }
        }.background(paper)
    }
}

import Cocoa
import UserNotifications
import WebKit

struct DaemonInfo: Codable {
    let pid: Int
    let host: String
    let port: Int
    let token: String
}

final class AppDelegate: NSObject, NSApplicationDelegate, WKScriptMessageHandler, WKNavigationDelegate, UNUserNotificationCenterDelegate {
    private var window: NSWindow!
    private var webView: WKWebView!
    private let hubDir = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".ai-hub")
    private var daemonInfoURL: URL { hubDir.appendingPathComponent("run/daemon.json") }
    private var bridgeDir: URL { hubDir.appendingPathComponent("tri-agent-bridge") }

    func applicationDidFinishLaunching(_ notification: Notification) {
        setupMenus()
        requestNotificationPermission()
        setupWindow()
        bootAndLoad()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        true
    }

    private func setupMenus() {
        let mainMenu = NSMenu()

        let appMenuItem = NSMenuItem()
        mainMenu.addItem(appMenuItem)
        let appMenu = NSMenu()
        appMenuItem.submenu = appMenu
        appMenu.addItem(withTitle: "关于 AI Hub 协同台", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        appMenu.addItem(NSMenuItem.separator())
        appMenu.addItem(withTitle: "重新加载界面", action: #selector(reloadWebView), keyEquivalent: "r")
        appMenu.addItem(NSMenuItem.separator())
        appMenu.addItem(withTitle: "退出 AI Hub 协同台", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")

        let editMenuItem = NSMenuItem()
        mainMenu.addItem(editMenuItem)
        let editMenu = NSMenu(title: "编辑")
        editMenuItem.submenu = editMenu
        editMenu.addItem(withTitle: "撤销", action: Selector(("undo:")), keyEquivalent: "z")
        editMenu.addItem(withTitle: "重做", action: Selector(("redo:")), keyEquivalent: "Z")
        editMenu.addItem(NSMenuItem.separator())
        editMenu.addItem(withTitle: "剪切", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        editMenu.addItem(withTitle: "拷贝", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: "粘贴", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(withTitle: "全选", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")

        NSApp.mainMenu = mainMenu
    }

    private func requestNotificationPermission() {
        let center = UNUserNotificationCenter.current()
        center.delegate = self
        center.requestAuthorization(options: [.alert, .sound]) { _, _ in }
    }

    private func setupWindow() {
        let contentRect = NSRect(x: 0, y: 0, width: 1400, height: 880)
        window = NSWindow(
            contentRect: contentRect,
            styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView],
            backing: .buffered,
            defer: false
        )
        window.title = "AI Hub 协同台"
        window.titleVisibility = .hidden
        window.titlebarAppearsTransparent = true
        window.minSize = NSSize(width: 960, height: 640)
        window.center()

        let config = WKWebViewConfiguration()
        config.userContentController.add(self, name: "aiHub")
        webView = WKWebView(frame: contentRect, configuration: config)
        webView.navigationDelegate = self
        webView.autoresizingMask = [.width, .height]
        window.contentView = webView
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    @objc private func reloadWebView() {
        webView.reload()
    }

    private func readHealthyDaemon() -> DaemonInfo? {
        guard let data = try? Data(contentsOf: daemonInfoURL),
              let info = try? JSONDecoder().decode(DaemonInfo.self, from: data) else {
            return nil
        }
        guard let url = URL(string: "http://\(info.host):\(info.port)/api/health") else { return nil }
        var req = URLRequest(url: url, timeoutInterval: 1.2)
        req.setValue(info.token, forHTTPHeaderField: "X-AI-Hub-Token")
        let sem = DispatchSemaphore(value: 0)
        var ok = false
        URLSession.shared.dataTask(with: req) { _, resp, _ in
            if let http = resp as? HTTPURLResponse, http.statusCode == 200 {
                ok = true
            }
            sem.signal()
        }.resume()
        _ = sem.wait(timeout: .now() + 1.5)
        return ok ? info : nil
    }

    private func ensureDaemon(completion: @escaping (DaemonInfo?) -> Void) {
        DispatchQueue.global(qos: .userInitiated).async {
            if let existing = self.readHealthyDaemon() {
                DispatchQueue.main.async { completion(existing) }
                return
            }

            let py = self.bridgeDir.appendingPathComponent(".venv/bin/python").path
            let daemonPy = self.bridgeDir.appendingPathComponent("daemon.py").path
            let proc = Process()
            proc.executableURL = URL(fileURLWithPath: py)
            proc.arguments = [daemonPy, "--port", "8765"]
            proc.currentDirectoryURL = self.bridgeDir
            var env = ProcessInfo.processInfo.environment
            env["PYTHONPATH"] = self.bridgeDir.path
            proc.environment = env
            proc.standardOutput = FileHandle.nullDevice
            proc.standardError = FileHandle.nullDevice
            try? proc.run()

            let deadline = Date().addingTimeInterval(10.0)
            while Date() < deadline {
                if let info = self.readHealthyDaemon() {
                    DispatchQueue.main.async { completion(info) }
                    return
                }
                Thread.sleep(forTimeInterval: 0.25)
            }
            DispatchQueue.main.async { completion(nil) }
        }
    }

    private func bootAndLoad() {
        webView.loadHTMLString(
            """
            <!doctype html><html lang="zh-CN"><body style="margin:0;height:100vh;display:flex;align-items:center;justify-content:center;font-family:-apple-system,'PingFang SC',sans-serif;background:#F7F6F2;color:#1C1C1E;">
            <div>正在连接 AI Hub 本地后台服务…</div></body></html>
            """,
            baseURL: nil
        )
        ensureDaemon { [weak self] info in
            guard let self = self else { return }
            guard let info = info else {
                self.webView.loadHTMLString(
                    """
                    <!doctype html><html lang="zh-CN"><body style="margin:0;height:100vh;display:flex;align-items:center;justify-content:center;font-family:-apple-system,'PingFang SC',sans-serif;background:#F7F6F2;color:#B42F26;">
                    <div>未能连接 ~/.ai-hub/tri-agent-bridge/daemon.py，请检查运行日志。</div></body></html>
                    """,
                    baseURL: nil
                )
                return
            }
            let encoded = info.token.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? info.token
            if let url = URL(string: "http://\(info.host):\(info.port)/?token=\(encoded)") {
                self.webView.load(URLRequest(url: url))
            }
        }
    }

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        guard let body = message.body as? [String: Any],
              let action = body["action"] as? String else { return }

        if action == "pickDirectory", let cbId = body["callbackId"] as? String {
            let panel = NSOpenPanel()
            panel.canChooseFiles = false
            panel.canChooseDirectories = true
            panel.allowsMultipleSelection = false
            panel.prompt = "选择目录"
            panel.beginSheetModal(for: window) { [weak self] response in
                let resultJS: String
                if response == .OK, let path = panel.url?.path,
                   let data = try? JSONSerialization.data(withJSONObject: [path]),
                   let arr = String(data: data, encoding: .utf8) {
                    resultJS = String(arr.dropFirst().dropLast())
                } else {
                    resultJS = "null"
                }
                if let cbData = try? JSONSerialization.data(withJSONObject: [cbId]),
                   let cbArr = String(data: cbData, encoding: .utf8) {
                    let cbLiteral = String(cbArr.dropFirst().dropLast())
                    self?.webView.evaluateJavaScript("window.__aiHubNativeCallback?.(\(cbLiteral), \(resultJS))", completionHandler: nil)
                }
            }
        } else if action == "notify" {
            let title = (body["title"] as? String) ?? "AI Hub 协同台"
            let text = (body["body"] as? String) ?? ""
            let content = UNMutableNotificationContent()
            content.title = title
            content.body = text
            content.sound = .default
            let req = UNNotificationRequest(identifier: UUID().uuidString, content: content, trigger: nil)
            UNUserNotificationCenter.current().add(req, withCompletionHandler: nil)
        }
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification, withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void) {
        completionHandler([.banner, .sound])
    }
}

let app = NSApplication.shared
app.setActivationPolicy(.regular)
let delegate = AppDelegate()
app.delegate = delegate
app.run()

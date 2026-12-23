// Couch Remote: a small native window around the remote page, which works only here.
// Starts the background server if it is not running, then shows http://127.0.0.1:8766 in a WKWebView.
// Build with macapp/build.sh.
import Cocoa
import WebKit

// Where the server is, and what runs it: written into Info.plist by macapp/build.sh.
func setting(_ key: String) -> String { Bundle.main.object(forInfoDictionaryKey: key) as? String ?? "" }
let projectDir = setting("ServerFolder")
let python = setting("ServerPython")
let base = "http://127.0.0.1:8766/"
let selfTest = CommandLine.arguments.contains("--selftest")

// Ask launchd first, otherwise start the script directly. ($1: the server's folder, $2: python)
let startServer = """
if ! curl -s -o /dev/null --max-time 1 \(base); then \
launchctl kickstart gui/$(id -u)/local.couch-remote 2>/dev/null || \
(cd "$1" && nohup "$2" -I firetv_remote.py --no-open >> "$HOME/Library/Logs/couch-remote.log" 2>&1 &); \
for i in $(seq 1 30); do curl -s -o /dev/null --max-time 1 \(base) && break; sleep 0.3; done; fi
"""

final class AppDelegate: NSObject, NSApplicationDelegate, WKNavigationDelegate, WKUIDelegate, WKDownloadDelegate,
                         WKScriptMessageHandler, NSWindowDelegate {
    var window: NSWindow!
    var web: WKWebView!
    var titleWatch: NSKeyValueObservation?
    var retry: DispatchWorkItem?

    func applicationDidFinishLaunching(_ note: Notification) {
        buildMenu()

        let cfg = WKWebViewConfiguration()
        cfg.mediaTypesRequiringUserActionForPlayback = []      // sound may start without a click
        // Web fullscreen inside a WKWebView leaves the page at its old size in a corner of the
        // screen, so it is off: the green button is the full screen. The "ftvr" handler tells
        // the page it runs in the app, where its expand button only hides the remote.
        cfg.preferences.isElementFullscreenEnabled = false
        cfg.userContentController.add(self, name: "ftvr")
        if #available(macOS 14.0, *) { cfg.preferences.inactiveSchedulingPolicy = .none }  // keep sound going in the background
        web = WKWebView(frame: .zero, configuration: cfg)
        web.navigationDelegate = self
        web.uiDelegate = self
        web.isInspectable = true
        web.allowsMagnification = false
        web.setValue(false, forKey: "drawsBackground")         // no white flash before the page paints

        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1280, height: 800),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable],
                          backing: .buffered, defer: false)
        window.title = "Couch Remote"
        window.backgroundColor = NSColor(calibratedRed: 0.07, green: 0.07, blue: 0.09, alpha: 1)
        window.contentView = web
        window.delegate = self
        window.contentMinSize = NSSize(width: 720, height: 460)
        window.collectionBehavior.insert(.fullScreenPrimary)
        window.center()
        window.setFrameAutosaveName("CouchRemoteWindow")      // remembers size and position
        window.makeKeyAndOrderFront(nil)
        titleWatch = web.observe(\.title) { [weak self] w, _ in
            if let t = w.title, !t.isEmpty { self?.window.title = t }
        }
        NSApp.activate(ignoringOtherApps: true)
        open()
        // For testing: FTVR_FULLSCREEN=1 enters native full screen (like the green button) after 4 s.
        if ProcessInfo.processInfo.environment["FTVR_FULLSCREEN"] == "1" {
            DispatchQueue.main.asyncAfter(deadline: .now() + 4) { self.window.toggleFullScreen(nil) }
        }
    }

    // ---- the page sends nothing for now; the handler only marks the app (see above)
    func userContentController(_ c: WKUserContentController, didReceive m: WKScriptMessage) {}
    func windowDidEnterFullScreen(_ n: Notification) {
        if ProcessInfo.processInfo.environment["FTVR_FULLSCREEN"] == "1" {   // test report
            DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) {
                self.web.evaluateJavaScript("innerWidth + 'x' + innerHeight + ' dpr ' + devicePixelRatio") { r, _ in
                    print("window", self.window.frame, "content", self.window.contentView?.frame ?? .zero,
                          "web", self.web.frame, "screen", self.window.screen?.frame ?? .zero,
                          "safe", self.web.safeAreaInsets, "page", r ?? "?")
                    fflush(stdout)
                }
            }
        }
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ app: NSApplication) -> Bool { true }

    // Start the server if needed (off the main thread), then load the page with the current token.
    @objc func open() {
        retry?.cancel()
        DispatchQueue.global().async {
            let p = Process()
            p.executableURL = URL(fileURLWithPath: "/bin/sh")
            p.arguments = ["-c", startServer, "sh", projectDir, python]
            try? p.run(); p.waitUntilExit()
            let tok = (try? String(contentsOfFile: projectDir + "/.token", encoding: .utf8))?
                .trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            DispatchQueue.main.async {
                self.web.load(URLRequest(url: URL(string: base + "?t=" + tok)!))
            }
        }
    }

    // ---- page could not be reached: say so and try again by itself
    func webView(_ w: WKWebView, didFailProvisionalNavigation n: WKNavigation!, withError e: Error) { failed() }
    func webView(_ w: WKWebView, didFail n: WKNavigation!, withError e: Error) {
        if (e as NSError).code != NSURLErrorCancelled { failed() }
    }
    func failed() {
        web.loadHTMLString("""
        <body style="margin:0;height:100vh;display:grid;place-items:center;background:#121217;color:#aaa;
        font:15px -apple-system">Starting the remote&hellip;</body>
        """, baseURL: nil)
        let item = DispatchWorkItem { [weak self] in self?.open() }
        retry = item
        DispatchQueue.main.asyncAfter(deadline: .now() + 3, execute: item)
    }
    // The server restarted or crashed: reload instead of showing a blank view.
    func webViewWebContentProcessDidTerminate(_ w: WKWebView) { open() }

    func webView(_ w: WKWebView, didFinish n: WKNavigation!) {
        // For testing: FTVR_EVAL holds JavaScript to run once the page has loaded.
        if let js = ProcessInfo.processInfo.environment["FTVR_EVAL"], w.url?.host == "127.0.0.1" {
            w.evaluateJavaScript(js)
        }
        guard selfTest, w.url?.host == "127.0.0.1" else { return }
        let js = """
        const r = {webcodecs: 'VideoDecoder' in window, audio: 'AudioContext' in window};
        if (r.webcodecs) r.h264 = (await VideoDecoder.isConfigSupported({codec: 'avc1.640028'})).supported;
        await new Promise(ok => setTimeout(ok, 4000));
        r.status = document.getElementById('status')?.innerText || '';
        r.fg = document.getElementById('fg')?.innerText || '';
        r.canvas = (() => { const c = document.querySelector('canvas'); return c ? c.width + 'x' + c.height : ''; })();
        """ + (CommandLine.arguments.contains("--shot") ? """
        document.getElementById('shot').click();
        await new Promise(ok => setTimeout(ok, 6000));
        """ : "") + """
        return JSON.stringify(r);
        """
        w.callAsyncJavaScript(js, arguments: [:], in: nil, in: .page) { res in
            print("selftest", (try? res.get()) as? String ?? "\(res)")
            fflush(stdout); NSApp.terminate(nil)
        }
    }

    // ---- links: the remote stays here, anything else opens in the default browser
    func webView(_ w: WKWebView, decidePolicyFor a: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        if a.shouldPerformDownload { decisionHandler(.download); return }
        if let u = a.request.url, let s = u.scheme, ["http", "https"].contains(s), u.host != "127.0.0.1" {
            NSWorkspace.shared.open(u); decisionHandler(.cancel); return
        }
        decisionHandler(.allow)
    }
    func webView(_ w: WKWebView, decidePolicyFor r: WKNavigationResponse,
                 decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        decisionHandler(r.canShowMIMEType ? .allow : .download)
    }
    func webView(_ w: WKWebView, createWebViewWith c: WKWebViewConfiguration, for a: WKNavigationAction,
                 windowFeatures f: WKWindowFeatures) -> WKWebView? {
        if let u = a.request.url { NSWorkspace.shared.open(u) }
        return nil
    }

    // ---- downloads (the screenshot button): save to ~/Downloads, never overwrite
    func webView(_ w: WKWebView, navigationAction a: WKNavigationAction, didBecome d: WKDownload) { d.delegate = self }
    func webView(_ w: WKWebView, navigationResponse r: WKNavigationResponse, didBecome d: WKDownload) { d.delegate = self }
    func download(_ d: WKDownload, decideDestinationUsing r: URLResponse, suggestedFilename name: String,
                  completionHandler: @escaping (URL?) -> Void) {
        let dir = FileManager.default.urls(for: .downloadsDirectory, in: .userDomainMask)[0]
        let stem = (name as NSString).deletingPathExtension, ext = (name as NSString).pathExtension
        var url = dir.appendingPathComponent(name), n = 2
        while FileManager.default.fileExists(atPath: url.path) {
            url = dir.appendingPathComponent("\(stem) \(n)" + (ext.isEmpty ? "" : ".\(ext)")); n += 1
        }
        completionHandler(url)
    }

    // ---- menu bar: the usual app, edit, view and window menus
    func buildMenu() {
        let main = NSMenu()
        func menu(_ title: String, _ items: [NSMenuItem]) {
            let m = NSMenu(title: title); items.forEach(m.addItem)
            let holder = NSMenuItem(); holder.submenu = m; main.addItem(holder)
        }
        func item(_ t: String, _ a: Selector?, _ k: String, _ mods: NSEvent.ModifierFlags = .command) -> NSMenuItem {
            let i = NSMenuItem(title: t, action: a, keyEquivalent: k); i.keyEquivalentModifierMask = mods; return i
        }
        menu("Couch Remote", [
            item("About Couch Remote", #selector(NSApplication.orderFrontStandardAboutPanel(_:)), ""),
            .separator(),
            item("Hide Couch Remote", #selector(NSApplication.hide(_:)), "h"),
            item("Hide Others", #selector(NSApplication.hideOtherApplications(_:)), "h", [.command, .option]),
            item("Show All", #selector(NSApplication.unhideAllApplications(_:)), ""),
            .separator(),
            item("Quit Couch Remote", #selector(NSApplication.terminate(_:)), "q"),
        ])
        menu("Edit", [
            item("Undo", Selector(("undo:")), "z"),
            item("Redo", Selector(("redo:")), "z", [.command, .shift]),
            .separator(),
            item("Cut", #selector(NSText.cut(_:)), "x"),
            item("Copy", #selector(NSText.copy(_:)), "c"),
            item("Paste", #selector(NSText.paste(_:)), "v"),
            item("Select All", #selector(NSText.selectAll(_:)), "a"),
        ])
        let reload = item("Reload", #selector(open), "r"); reload.target = self
        menu("View", [
            reload,
            item("Enter Full Screen", #selector(NSWindow.toggleFullScreen(_:)), "f", [.command, .control]),
        ])
        let win = [
            item("Minimize", #selector(NSWindow.performMiniaturize(_:)), "m"),
            item("Zoom", #selector(NSWindow.performZoom(_:)), ""),
            item("Close", #selector(NSWindow.performClose(_:)), "w"),
        ]
        menu("Window", win)
        NSApp.mainMenu = main
        NSApp.windowsMenu = main.items.last?.submenu
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()

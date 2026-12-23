// uishot: a picture of the remote's page without opening a window on screen.
// Built and run by dev/uishot (see there for the options).
//
// Loads the page in a web view inside a borderless window placed far off screen, runs the
// given JavaScript (for example to open a panel), waits until a condition holds, then saves
// a PNG of one element. The page sees a "ftvr" message handler, so it acts as in the Mac app.
import AppKit
import WebKit

struct Options {
    var url = ""
    var out = "ui.png"
    var js = ""
    // The page talks to the server over a WebSocket: commands sent before it opens are lost.
    var ready = "typeof ws !== 'undefined' && ws && ws.readyState === 1"
    var until = "true"
    var element = "body"
    var width = 1250.0
    var height = 830.0
    var timeout = 20.0
    var printExpr = ""   // print this expression's value (JSON) instead of taking a picture
}

func fail(_ msg: String) -> Never {
    FileHandle.standardError.write(("uishot: " + msg + "\n").data(using: .utf8)!)
    exit(1)
}

func parse() -> Options {
    var o = Options()
    var args = Array(CommandLine.arguments.dropFirst())
    func next(_ name: String) -> String {
        if args.isEmpty { fail("\(name) needs a value") }
        return args.removeFirst()
    }
    while !args.isEmpty {
        let a = args.removeFirst()
        switch a {
        case "--url": o.url = next(a)
        case "--out": o.out = next(a)
        case "--js": o.js = next(a)
        case "--until": o.until = next(a)
        case "--ready": o.ready = next(a)
        case "--el": o.element = next(a)
        case "--size":
            let p = next(a).split(separator: "x").compactMap { Double($0) }
            if p.count != 2 { fail("--size is WIDTHxHEIGHT") }
            o.width = p[0]; o.height = p[1]
        case "--timeout": o.timeout = Double(next(a)) ?? o.timeout
        case "--print": o.printExpr = next(a)
        default: fail("unknown option \(a)")
        }
    }
    if o.url.isEmpty { fail("--url is required") }
    return o
}

/// A JavaScript string literal for s.
func jsString(_ s: String) -> String {
    let data = try! JSONSerialization.data(withJSONObject: [s])
    let arr = String(data: data, encoding: .utf8)!
    return String(arr.dropFirst().dropLast())
}

final class Shot: NSObject, WKNavigationDelegate, WKScriptMessageHandler {
    let o: Options
    var window: NSWindow!
    var web: WKWebView!
    var started = Date()

    init(_ o: Options) { self.o = o }

    func start() {
        let cfg = WKWebViewConfiguration()
        cfg.userContentController.add(self, name: "ftvr")   // the page then acts as in the Mac app
        let frame = NSRect(x: 0, y: 0, width: o.width, height: o.height)
        web = WKWebView(frame: frame, configuration: cfg)
        web.navigationDelegate = self
        // A window off screen counts as hidden, and WebKit stops painting hidden pages
        // (no frames, no snapshot). Ask it to keep painting (WebKit SPI, checked first).
        let sel = Selector(("_setWindowOcclusionDetectionEnabled:"))
        if web.responds(to: sel) {
            typealias SetBool = @convention(c) (AnyObject, Selector, Bool) -> Void
            unsafeBitCast(web.method(for: sel), to: SetBool.self)(web, sel, false)
        }
        // Off screen, but a real window: the page lays out and paints as it would for a person.
        window = NSWindow(contentRect: NSRect(x: -20000, y: -20000, width: o.width, height: o.height),
                          styleMask: [.borderless], backing: .buffered, defer: false)
        window.contentView = web
        window.orderFrontRegardless()
        web.load(URLRequest(url: URL(string: o.url)!))
        DispatchQueue.main.asyncAfter(deadline: .now() + o.timeout + 5) { fail("timed out") }
    }

    func userContentController(_ c: WKUserContentController, didReceive m: WKScriptMessage) {}

    func webView(_ w: WKWebView, didFail n: WKNavigation!, withError e: Error) { fail("load failed: \(e)") }
    func webView(_ w: WKWebView, didFailProvisionalNavigation n: WKNavigation!, withError e: Error) {
        fail("could not load the page (is the server running?): \(e.localizedDescription)")
    }

    func webView(_ w: WKWebView, didFinish n: WKNavigation!) {
        let body = """
        const end = Date.now() + \(Int(o.timeout * 1000));
        const holds = f => { try { return !!f(); } catch (e) { return false; } };
        const waitFor = async (f, what) => {
          while (!holds(f)) {
            if (Date.now() > end) throw new Error(what + " never became true");
            await new Promise(r => setTimeout(r, 50));
          }
        };
        await waitFor(() => (\(o.ready)), "--ready " + \(jsString(o.ready)));
        \(o.js)
        ;await waitFor(() => (\(o.until)), "--until " + \(jsString(o.until)));
        if (\(jsString(o.printExpr))) return JSON.stringify(await (\(o.printExpr.isEmpty ? "null" : o.printExpr)));
        // Let layout and painting catch up (animation frames, if the page gets them; else a pause).
        await Promise.race([new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))),
                            new Promise(r => setTimeout(r, 250))]);
        const el = document.querySelector(\(jsString(o.element)));
        if (!el) throw new Error("no element matches " + \(jsString(o.element)));
        const r = el.getBoundingClientRect();
        return [r.x, r.y, r.width, r.height];
        """
        w.callAsyncJavaScript(body, arguments: [:], in: nil, in: .page) { result in
            switch result {
            case .failure(let e): fail("page script: \(e)")
            case .success(let v):
                if !self.o.printExpr.isEmpty { print(v as? String ?? "null"); exit(0) }
                guard let r = v as? [Double], r.count == 4, r[2] > 0, r[3] > 0 else {
                    fail("the element has no size (hidden?)")
                }
                self.snap(CGRect(x: r[0], y: r[1], width: min(r[2], self.o.width - r[0]),
                                 height: min(r[3], self.o.height - r[1])))
            }
        }
    }

    func snap(_ rect: CGRect) {
        let cfg = WKSnapshotConfiguration()
        cfg.rect = rect
        web.takeSnapshot(with: cfg) { image, error in
            guard let image = image,
                  let cg = image.cgImage(forProposedRect: nil, context: nil, hints: nil) else {
                fail("snapshot failed: \(String(describing: error))")
            }
            let png = NSBitmapImageRep(cgImage: cg).representation(using: .png, properties: [:])!
            do { try png.write(to: URL(fileURLWithPath: self.o.out)) } catch { fail("could not write \(self.o.out)") }
            print("\(self.o.out)  \(cg.width)x\(cg.height)  \(String(format: "%.1f", Date().timeIntervalSince(self.started)))s")
            exit(0)
        }
    }
}

let app = NSApplication.shared
app.setActivationPolicy(.accessory)   // no Dock icon, no menu bar, never takes focus
let shot = Shot(parse())
shot.start()
app.run()

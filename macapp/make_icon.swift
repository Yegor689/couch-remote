// Draws the app icon (a remote on a dark rounded square) and writes AppIcon.icns. Run: swift make_icon.swift
import Cocoa

func render(_ px: Int) -> Data {
    let s = CGFloat(px)
    let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: px, pixelsHigh: px, bitsPerSample: 8,
                               samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
                               colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
    let u = s / 1024                                   // design on a 1024 grid
    // background tile, inset like other macOS icons
    let tile = NSRect(x: 100 * u, y: 100 * u, width: 824 * u, height: 824 * u)
    NSGraphicsContext.current!.cgContext.setShadow(offset: CGSize(width: 0, height: -10 * u), blur: 24 * u,
                                                   color: NSColor.black.withAlphaComponent(0.35).cgColor)
    let bg = NSBezierPath(roundedRect: tile, xRadius: 185 * u, yRadius: 185 * u)
    NSGradient(starting: NSColor(calibratedRed: 0.20, green: 0.22, blue: 0.30, alpha: 1),
               ending: NSColor(calibratedRed: 0.07, green: 0.07, blue: 0.10, alpha: 1))!.draw(in: bg, angle: -90)
    NSGraphicsContext.current!.cgContext.setShadow(offset: .zero, blur: 0, color: nil)
    // remote body
    let body = NSRect(x: 382 * u, y: 170 * u, width: 260 * u, height: 684 * u)
    NSGradient(starting: NSColor(white: 0.96, alpha: 1), ending: NSColor(white: 0.80, alpha: 1))!
        .draw(in: NSBezierPath(roundedRect: body, xRadius: 130 * u, yRadius: 130 * u), angle: -90)
    // d-pad ring and centre button
    let cx = 512 * u, cy = 640 * u
    NSColor(white: 0.17, alpha: 1).setFill()
    NSBezierPath(ovalIn: NSRect(x: cx - 100 * u, y: cy - 100 * u, width: 200 * u, height: 200 * u)).fill()
    NSColor(white: 0.88, alpha: 1).setFill()
    NSBezierPath(ovalIn: NSRect(x: cx - 46 * u, y: cy - 46 * u, width: 92 * u, height: 92 * u)).fill()
    // two rows of small buttons
    NSColor(white: 0.30, alpha: 1).setFill()
    for (row, y) in [440, 340].enumerated() {
        for x in [452, 572] {
            let r: CGFloat = row == 0 ? 34 : 28
            NSBezierPath(ovalIn: NSRect(x: CGFloat(x) * u - r * u, y: CGFloat(y) * u - r * u,
                                        width: 2 * r * u, height: 2 * r * u)).fill()
        }
    }
    // accent: the orange of a play button
    NSColor(calibratedRed: 1.0, green: 0.60, blue: 0.0, alpha: 1).setFill()
    NSBezierPath(roundedRect: NSRect(x: 462 * u, y: 245 * u, width: 100 * u, height: 26 * u),
                 xRadius: 13 * u, yRadius: 13 * u).fill()
    NSGraphicsContext.restoreGraphicsState()
    return rep.representation(using: .png, properties: [:])!
}

let dir = URL(fileURLWithPath: CommandLine.arguments.count > 1 ? CommandLine.arguments[1] : "AppIcon.iconset")
try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
for base in [16, 32, 128, 256, 512] {
    try! render(base).write(to: dir.appendingPathComponent("icon_\(base)x\(base).png"))
    try! render(base * 2).write(to: dir.appendingPathComponent("icon_\(base)x\(base)@2x.png"))
}

// Draws macos/AppIcon.icns: swift tools/make_icon.swift macos/AppIcon.icns
// Three stacked cards, the top one marked: many sessions, and the one to go back to.
import AppKit

func draw(_ size: Int) -> Data {
    let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: size, pixelsHigh: size, bitsPerSample: 8, samplesPerPixel: 4,
                               hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
    let scale = NSAffineTransform(); scale.scale(by: CGFloat(size) / 1024); scale.concat()
    let tile = NSBezierPath(roundedRect: NSRect(x: 100, y: 100, width: 824, height: 824), xRadius: 186, yRadius: 186)
    NSGradient(starting: NSColor(srgbRed: 0.31, green: 0.55, blue: 0.44, alpha: 1),
               ending: NSColor(srgbRed: 0.13, green: 0.29, blue: 0.23, alpha: 1))!.draw(in: tile, angle: -90)
    func layer(_ y: CGFloat, _ color: NSColor) {
        let p = NSBezierPath()
        p.move(to: NSPoint(x: 512, y: y + 150)); p.line(to: NSPoint(x: 782, y: y))
        p.line(to: NSPoint(x: 512, y: y - 150)); p.line(to: NSPoint(x: 242, y: y)); p.close()
        p.lineJoinStyle = .round; p.lineWidth = 44
        color.setFill(); color.setStroke(); p.fill(); p.stroke()
    }
    layer(380, NSColor(srgbRed: 0.42, green: 0.63, blue: 0.53, alpha: 1))
    layer(500, NSColor(srgbRed: 0.68, green: 0.82, blue: 0.74, alpha: 1))
    layer(620, NSColor(srgbRed: 0.97, green: 0.98, blue: 0.95, alpha: 1))
    NSColor(srgbRed: 0.84, green: 0.39, blue: 0.22, alpha: 1).setFill()
    NSBezierPath(ovalIn: NSRect(x: 447, y: 583, width: 130, height: 74)).fill()
    NSGraphicsContext.restoreGraphicsState()
    return rep.representation(using: .png, properties: [:])!
}

let out = CommandLine.arguments[1]
let set = FileManager.default.temporaryDirectory.appendingPathComponent("wwi-\(UUID().uuidString).iconset")
try FileManager.default.createDirectory(at: set, withIntermediateDirectories: true)
for base in [16, 32, 128, 256, 512] {
    try draw(base).write(to: set.appendingPathComponent("icon_\(base)x\(base).png"))
    try draw(base * 2).write(to: set.appendingPathComponent("icon_\(base)x\(base)@2x.png"))
}
let tool = Process()
tool.executableURL = URL(fileURLWithPath: "/usr/bin/iconutil")
tool.arguments = ["-c", "icns", set.path, "-o", out]
try tool.run(); tool.waitUntilExit()
try FileManager.default.removeItem(at: set)
exit(tool.terminationStatus)

import Cocoa

guard CommandLine.arguments.count == 3 else {
    fputs("Usage: make_squircle_png <input_img> <output_1024_png>\n", stderr)
    exit(1)
}

let inPath = CommandLine.arguments[1]
let outPath = CommandLine.arguments[2]

guard let srcImage = NSImage(contentsOfFile: inPath) else {
    fputs("Failed to load image: \(inPath)\n", stderr)
    exit(1)
}

let size: CGFloat = 1024
let rep = NSBitmapImageRep(
    bitmapDataPlanes: nil,
    pixelsWide: Int(size),
    pixelsHigh: Int(size),
    bitsPerSample: 8,
    samplesPerPixel: 4,
    hasAlpha: true,
    isPlanar: false,
    colorSpaceName: .deviceRGB,
    bytesPerRow: 0,
    bitsPerPixel: 0
)!

NSGraphicsContext.saveGraphicsState()
let ctx = NSGraphicsContext(bitmapImageRep: rep)!
NSGraphicsContext.current = ctx
NSColor.clear.set()
NSRect(x: 0, y: 0, width: size, height: size).fill()

// macOS Big Sur+ / Sonoma+ icon grid: ~824x824 squircle centered in 1024x1024 with subtle drop shadow.
let inset: CGFloat = 100
let iconRect = NSRect(x: inset, y: inset, width: size - inset * 2, height: size - inset * 2)
let radius: CGFloat = iconRect.width * 0.225

let shadow = NSShadow()
shadow.shadowOffset = NSSize(width: 0, height: -10)
shadow.shadowBlurRadius = 22
shadow.shadowColor = NSColor(calibratedWhite: 0, alpha: 0.22)

NSGraphicsContext.saveGraphicsState()
shadow.set()
let squircle = NSBezierPath(roundedRect: iconRect, xRadius: radius, yRadius: radius)
NSColor.white.setFill()
squircle.fill()
NSGraphicsContext.restoreGraphicsState()

NSGraphicsContext.saveGraphicsState()
squircle.addClip()
srcImage.draw(in: iconRect, from: .zero, operation: .sourceOver, fraction: 1.0)
// Subtle inner hairline border for light-paper precision
NSColor(calibratedWhite: 0.0, alpha: 0.09).setStroke()
squircle.lineWidth = 2.0
squircle.stroke()
NSGraphicsContext.restoreGraphicsState()

NSGraphicsContext.restoreGraphicsState()

guard let pngData = rep.representation(using: .png, properties: [:]) else {
    fputs("Failed to encode PNG\n", stderr)
    exit(1)
}
try pngData.write(to: URL(fileURLWithPath: outPath))
print("Created squircle icon PNG at \(outPath)")

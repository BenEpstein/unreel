import AppKit

let args = CommandLine.arguments
guard args.count >= 3 else {
    FileHandle.standardError.write("usage: card.swift <out.png> <line>...\n".data(using: .utf8)!)
    exit(2)
}
let width = 1280, height = 720
let rep = NSBitmapImageRep(
    bitmapDataPlanes: nil, pixelsWide: width, pixelsHigh: height, bitsPerSample: 8, samplesPerPixel: 4,
    hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
NSGraphicsContext.saveGraphicsState()
NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
NSColor.white.setFill()
NSRect(x: 0, y: 0, width: width, height: height).fill()
let centered = NSMutableParagraphStyle()
centered.alignment = .center
let style: [NSAttributedString.Key: Any] = [
    .font: NSFont.boldSystemFont(ofSize: 64), .foregroundColor: NSColor.black, .paragraphStyle: centered,
]
for (i, line) in args.dropFirst(2).enumerated() {
    let top = height - 160 - i * 150
    (line as NSString).draw(in: NSRect(x: 40, y: top, width: width - 80, height: 100), withAttributes: style)
}
NSGraphicsContext.restoreGraphicsState()
try rep.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: args[1]))

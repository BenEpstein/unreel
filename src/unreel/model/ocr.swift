import Foundation
import ImageIO
import Vision

func fail(_ message: String) -> Never {
    FileHandle.standardError.write((message + "\n").data(using: .utf8)!)
    exit(1)
}

let usage = "usage: unreel-ocr [--text] [--looks] <folder of .jpg frames>, at least one of the two"
let arguments = Array(CommandLine.arguments.dropFirst())
let asked = Set(arguments.dropLast())
guard let path = arguments.last, !asked.isEmpty, asked.isSubset(of: ["--text", "--looks"]),
      asked.count == arguments.count - 1
else { fail(usage) }
let readText = asked.contains("--text")
let readLook = asked.contains("--looks")
let folder = URL(fileURLWithPath: path)
guard let names = try? FileManager.default.contentsOfDirectory(atPath: folder.path) else {
    fail("cannot list \(folder.path)")
}

func textLines(_ handler: VNImageRequestHandler, _ url: URL) -> [[String: Any]] {
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.usesLanguageCorrection = true
    request.automaticallyDetectsLanguage = true
    do {
        try handler.perform([request])
    } catch {
        fail("Vision failed on \(url.path): \(error)")
    }
    // Vision's origin is bottom left: sort top to bottom, then left to right.
    let found = (request.results ?? []).sorted { a, b in
        let (rowA, rowB) = ((a.boundingBox.midY * 100).rounded(), (b.boundingBox.midY * 100).rounded())
        return rowA != rowB ? rowA > rowB : a.boundingBox.minX < b.boundingBox.minX
    }
    // The box is x0, y0, x1, y1 in thousandths of the frame, flipped to a top left origin.
    return found.compactMap { result in
        guard let best = result.topCandidates(1).first else { return nil }
        let b = result.boundingBox
        let box = [b.minX, 1 - b.maxY, b.maxX, 1 - b.minY].map { Int(($0 * 1000).rounded()) }
        return ["text": best.string, "box": box, "confidence": best.confidence]
    }
}

// The feature print's own floats, base64: their Euclidean distance is the distance Vision's computeDistance gives.
func look(_ handler: VNImageRequestHandler, _ url: URL) -> String {
    let request = VNGenerateImageFeaturePrintRequest()
    do {
        try handler.perform([request])
    } catch {
        fail("Vision's feature print failed on \(url.path): \(error)")
    }
    guard let feature = request.results?.first, feature.elementType == .float else {
        fail("Vision gave no feature print of floats for \(url.path)")
    }
    return feature.data.base64EncodedString()
}

for name in names.filter({ $0.hasSuffix(".jpg") }).sorted() {
    autoreleasepool {
        let url = folder.appendingPathComponent(name)
        guard let source = CGImageSourceCreateWithURL(url as CFURL, nil),
              let image = CGImageSourceCreateImageAtIndex(source, 0, nil)
        else { fail("cannot read \(url.path)") }
        let handler = VNImageRequestHandler(cgImage: image, options: [:])
        var row: [String: Any] = ["file": name]
        if readLook {
            row["look"] = look(handler, url)
        }
        if readText {
            row["lines"] = textLines(handler, url)
        }
        guard let data = try? JSONSerialization.data(withJSONObject: row, options: [.sortedKeys, .withoutEscapingSlashes]) else {
            fail("cannot encode the text of \(url.path)")
        }
        print(String(data: data, encoding: .utf8)!)
    }
}

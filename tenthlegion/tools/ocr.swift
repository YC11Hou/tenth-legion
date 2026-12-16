// SPDX-License-Identifier: MIT
// On-device text recognition (Apple Vision) for screenshots used as completion proofs: no network, no model call.
// Usage: ocr <image> -> one JSON object {"w","h","lines":[{"t","x","y","h"}]} (x / y / h are fractions, y from top).
// Compiled once by tenthlegion/dispatch/donecheck.py into tenthlegion/state/bin/ocr (a swift script takes ~25 s to start).
import AppKit
import Foundation
import Vision

guard CommandLine.arguments.count > 1 else { FileHandle.standardError.write("usage: ocr <image>\n".data(using: .utf8)!); exit(2) }
let url = URL(fileURLWithPath: CommandLine.arguments[1])
guard let img = NSImage(contentsOf: url),
      let cg = img.cgImage(forProposedRect: nil, context: nil, hints: nil) else {
    FileHandle.standardError.write("cannot load image\n".data(using: .utf8)!); exit(3)
}
let req = VNRecognizeTextRequest()
req.recognitionLevel = .accurate
req.recognitionLanguages = ["zh-Hans", "en-US"]
req.usesLanguageCorrection = true
do { try VNImageRequestHandler(cgImage: cg).perform([req]) } catch { FileHandle.standardError.write("ocr failed\n".data(using: .utf8)!); exit(4) }
var lines: [[String: Any]] = []
for o in req.results ?? [] {
    guard let t = o.topCandidates(1).first else { continue }
    let b = o.boundingBox
    lines.append(["t": t.string, "x": Double(b.minX), "y": Double(1 - b.maxY), "h": Double(b.height)])
}
let out: [String: Any] = ["w": cg.width, "h": cg.height, "lines": lines]
let data = try! JSONSerialization.data(withJSONObject: out, options: [])
print(String(data: data, encoding: .utf8)!)

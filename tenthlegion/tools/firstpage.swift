// SPDX-License-Identifier: MIT
// The first page of a PDF as small pictures a phone shows before the file is there: firstpage IN.pdf OUT.avif MAX_BYTES [OUT.avif MAX_BYTES]
// Prints "<width> <height> <bytes>" for each. AVIF: a page of small text at half the bytes of HEIC or JPEG. Compiled once by tenthlegion/web/firstpage.py.
import CoreGraphics
import Foundation
import ImageIO

func fail(_ why: String) -> Never { FileHandle.standardError.write(Data((why + "\n").utf8)); exit(1) }

let args = CommandLine.arguments
guard args.count > 3 else { fail("usage: firstpage IN.pdf OUT.avif MAX_BYTES [OUT.avif MAX_BYTES]") }
guard let doc = CGPDFDocument(URL(fileURLWithPath: args[1]) as CFURL), doc.isUnlocked, let page = doc.page(at: 1) else { fail("no page") }

let crop = page.getBoxRect(.cropBox), turned = page.rotationAngle % 180 != 0
let size = turned ? CGSize(width: crop.height, height: crop.width) : crop.size
guard size.width > 1, size.height > 1 else { fail("empty page") }

func draw(_ width: CGFloat) -> CGImage? {
    let scale = min(width / size.width, 2600 / size.height), w = Int((size.width * scale).rounded()), h = Int((size.height * scale).rounded())
    guard w > 0, h > 0, let c = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpace(name: CGColorSpace.sRGB)!,
                                          bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else { return nil }
    c.setFillColor(CGColor(red: 1, green: 1, blue: 1, alpha: 1))
    c.fill(CGRect(x: 0, y: 0, width: w, height: h))
    c.interpolationQuality = .high
    c.setAllowsFontSmoothing(false)        // made for this Mac's screen: heavier strokes, and more bytes
    c.scaleBy(x: CGFloat(w) / size.width, y: CGFloat(h) / size.height)
    // Not getDrawingTransform for the scale: it never enlarges a page.
    c.concatenate(page.getDrawingTransform(.cropBox, rect: CGRect(origin: .zero, size: size), rotate: 0, preserveAspectRatio: true))
    c.clip(to: crop)
    c.drawPDFPage(page)
    return c.makeImage()
}

func pack(_ image: CGImage, _ quality: Double) -> Data? {
    let data = NSMutableData()
    guard let to = CGImageDestinationCreateWithData(data, "public.avif" as CFString, 1, nil) else { return nil }
    CGImageDestinationAddImage(to, image, [kCGImageDestinationLossyCompressionQuality: quality] as CFDictionary)
    return CGImageDestinationFinalize(to) ? data as Data : nil
}

/// The best looking one of at most MOST bytes: the widest that still keeps a fair quality, else the smallest there is.
func fit(_ most: Int, _ widths: [CGFloat], _ qualities: [Double]) -> (CGImage, Data)? {
    var least: (CGImage, Data)?
    for width in widths {
        guard let image = draw(width) else { return nil }
        for quality in qualities {
            guard let data = pack(image, quality) else { return nil }
            if data.count < least?.1.count ?? .max { least = (image, data) }
            if data.count <= most { return (image, data) }
        }
    }
    return least
}

for i in stride(from: 2, to: args.count - 1, by: 2) {
    let most = Int(args[i + 1]) ?? 0, sharp = most > 50_000
    guard let (image, data) = fit(most, sharp ? [1080, 900, 720, 540] : [900, 800, 720, 640, 540, 400], sharp ? [0.5, 0.3, 0.2, 0.14, 0.1, 0.07] : [0.2, 0.14, 0.1, 0.07]) else { fail("not packed") }
    do { try data.write(to: URL(fileURLWithPath: args[i]), options: .atomic) } catch { fail("\(error)") }
    print(image.width, image.height, data.count)
}

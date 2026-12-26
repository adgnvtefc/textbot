// Turn any photo file into a plain JPEG for a model: upright, no bigger than a given side, and
// with nothing but its pixels (no location, no camera details).
// usage: swift photo.swift <photo> <out.jpg> <longest side, in pixels>
import Foundation
import ImageIO
import UniformTypeIdentifiers

func fail(_ why: String) -> Never {
    FileHandle.standardError.write((why + "\n").data(using: .utf8)!)
    exit(1)
}

let args = CommandLine.arguments
guard args.count == 4, let side = Int(args[3]), side > 0 else { fail("usage: photo.swift <photo> <out.jpg> <longest side>") }
guard let source = CGImageSourceCreateWithURL(URL(fileURLWithPath: args[1]) as CFURL, nil) else { fail("not a file that can be opened") }
let options: [CFString: Any] = [
    kCGImageSourceCreateThumbnailFromImageAlways: true,   // from the photo itself, not a small preview stored in it
    kCGImageSourceCreateThumbnailWithTransform: true,     // turned upright, as its orientation tag says
    kCGImageSourceThumbnailMaxPixelSize: side,
]
guard let image = CGImageSourceCreateThumbnailAtIndex(source, 0, options as CFDictionary) else { fail("not an image") }
guard let out = CGImageDestinationCreateWithURL(URL(fileURLWithPath: args[2]) as CFURL, UTType.jpeg.identifier as CFString, 1, nil) else { fail("can't write there") }
// Only the pixels are handed over, so nothing else the file held is written.
CGImageDestinationAddImage(out, image, [kCGImageDestinationLossyCompressionQuality: 0.8] as CFDictionary)
guard CGImageDestinationFinalize(out) else { fail("couldn't write the JPEG") }

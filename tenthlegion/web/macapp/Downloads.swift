// SPDX-License-Identifier: MIT
import Cocoa
import WebKit

// The file card's save button (a download link, static/js/rich.js) in TenthLegion.app: WKWebView does nothing with a download
// unless someone takes it, so it is saved into DIR (~/Downloads) under a free name and then handed to REVEAL (Finder).
final class Downloads: NSObject, WKDownloadDelegate {
    let dir: URL
    let reveal: (URL) -> Void
    private var dest: [ObjectIdentifier: URL] = [:]

    init(dir: URL = FileManager.default.urls(for: .downloadsDirectory, in: .userDomainMask)[0],
         reveal: @escaping (URL) -> Void = { NSWorkspace.shared.activateFileViewerSelecting([$0]) }) {
        self.dir = dir
        self.reveal = reveal
    }

    // Navigation delegate hooks: a link with `download`, or a response sent as an attachment, becomes a download.
    func policy(for action: WKNavigationAction) -> WKNavigationActionPolicy? { action.shouldPerformDownload ? .download : nil }
    func policy(for response: WKNavigationResponse) -> WKNavigationResponsePolicy? {
        let d = (response.response as? HTTPURLResponse)?.value(forHTTPHeaderField: "Content-Disposition") ?? ""
        return d.lowercased().hasPrefix("attachment") ? .download : nil
    }

    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse, suggestedFilename: String,
                  completionHandler: @escaping (URL?) -> Void) {
        let name = suggestedFilename.isEmpty ? "file" : suggestedFilename
        let base = (name as NSString).deletingPathExtension, ext = (name as NSString).pathExtension
        var url = dir.appendingPathComponent(name), n = 2
        while FileManager.default.fileExists(atPath: url.path) {
            url = dir.appendingPathComponent(ext.isEmpty ? "\(base) \(n)" : "\(base) \(n).\(ext)"); n += 1
        }
        dest[ObjectIdentifier(download)] = url
        completionHandler(url)
    }

    func downloadDidFinish(_ download: WKDownload) {
        if let url = dest.removeValue(forKey: ObjectIdentifier(download)) { reveal(url) }
    }

    func download(_ download: WKDownload, didFailWithError error: Error, resumeData: Data?) {
        dest.removeValue(forKey: ObjectIdentifier(download))
        NSLog("Tenth Legion: download failed: \(error.localizedDescription)")
    }
}

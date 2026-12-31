// SPDX-License-Identifier: MIT
import Foundation

/// What the phone has to tell the Mac about opened files, kept on disk until the link has carried it: a file opened with no
/// network, or a reader closed because nothing came, is just what must not be missing from the record.
@MainActor
public final class OpenNotes {
    private let file: URL, send: ([String: Any]) async -> Bool
    private var waiting: [[String: Any]]
    private var sending = false
    var waitingCount: Int { waiting.count }
    public static let most = 60

    public init(file: URL, send: @escaping ([String: Any]) async -> Bool) {
        self.file = file
        self.send = send
        waiting = (try? Data(contentsOf: file)).flatMap { try? JSONSerialization.jsonObject(with: $0) as? [[String: Any]] } ?? []
    }

    public func add(_ note: [String: Any]) {
        waiting = Array((waiting + [note]).suffix(Self.most))
        save()
        flush()
    }

    /// Everything that waits, in order; one that does not get through stays, with those behind it.
    public func flush() {
        guard !sending, !waiting.isEmpty else { return }
        sending = true
        Task {
            while let note = waiting.first, await send(note) {
                if !waiting.isEmpty { waiting.removeFirst() }
                save()
            }
            sending = false
        }
    }

    public func clear() { waiting = []; save() }

    private func save() {
        guard !waiting.isEmpty else { try? FileManager.default.removeItem(at: file); return }
        try? FileManager.default.createDirectory(at: file.deletingLastPathComponent(), withIntermediateDirectories: true)
        try? JSONSerialization.data(withJSONObject: waiting).write(to: file, options: .atomic)
    }
}

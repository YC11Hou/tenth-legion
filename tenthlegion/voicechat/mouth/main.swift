// SPDX-License-Identifier: MIT
// mouth: one long-lived speech synthesizer for the the wake phrase listener (voicechat/README.md 2.7). `say` starts a new
// process and loads the voice for every line (measured 5.7-6.5 s for two characters on a busy Mac); this keeps the
// voice loaded and speaks a line the moment it arrives. stdin: JSON lines {"say": text, "id": n} | {"play": path,
// "id": n} | {"stop": true}; stdout: {"event": "start"|"done"|"stopped", "id": n, "t": epoch} as each line is heard.
import AVFoundation
import AppKit

final class Mouth: NSObject, AVSpeechSynthesizerDelegate, NSSoundDelegate {
    let synth = AVSpeechSynthesizer()
    let voice: AVSpeechSynthesisVoice?
    let rate: Float
    var queue: [(Int, String, Bool)] = []          // (id, text or sound file path, is a sound file)
    var current: Int? = nil
    var sound: NSSound? = nil
    var spoken: AVSpeechUtterance? = nil          // the utterance of `current`; callbacks of any other one are ignored

    init(voice name: String, rate: Float) {
        voice = AVSpeechSynthesisVoice.speechVoices().first { $0.name == name && $0.language.hasPrefix("zh") }
            ?? AVSpeechSynthesisVoice(language: "zh-CN")
        self.rate = rate
        super.init()
        synth.delegate = self
    }

    func emit(_ event: String, _ id: Int) {
        FileHandle.standardOutput.write("{\"event\":\"\(event)\",\"id\":\(id),\"t\":\(Date().timeIntervalSince1970)}\n".data(using: .utf8)!)
    }

    func handle(_ msg: [String: Any]) {
        if msg["stop"] != nil {
            queue.removeAll()
            if let id = current {
                current = nil
                spoken = nil
                synth.stopSpeaking(at: .immediate)
                sound?.stop()
                emit("stopped", id)
            }
            return
        }
        let id = msg["id"] as? Int ?? 0
        if let text = msg["say"] as? String { queue.append((id, text, false)) }
        if let path = msg["play"] as? String { queue.append((id, path, true)) }
        next()
    }

    func next() {
        guard current == nil, !queue.isEmpty else { return }
        let (id, item, isSound) = queue.removeFirst()
        current = id
        if isSound {
            guard let s = NSSound(contentsOfFile: item, byReference: true) else { current = nil; emit("done", id); return next() }
            sound = s
            s.delegate = self
            emit("start", id)
            s.play()
        } else {
            let u = AVSpeechUtterance(string: item)
            u.voice = voice
            u.rate = rate
            spoken = u
            synth.speak(u)
        }
    }

    func speechSynthesizer(_ s: AVSpeechSynthesizer, didStart u: AVSpeechUtterance) {
        if u === spoken, let id = current { emit("start", id) }
    }

    func speechSynthesizer(_ s: AVSpeechSynthesizer, didFinish u: AVSpeechUtterance) {
        guard u === spoken else { return }
        spoken = nil
        if let id = current { current = nil; emit("done", id) }
        next()
    }

    func sound(_ sound: NSSound, didFinishPlaying flag: Bool) {
        if let id = current { current = nil; emit("done", id) }
        next()
    }
}

setvbuf(stdout, nil, _IOLBF, 0)
var name = "Tingting", rate: Float = 0.55
var it = CommandLine.arguments.dropFirst().makeIterator()
while let a = it.next() {
    if a == "--voice" { name = it.next() ?? name }
    if a == "--rate" { rate = Float(it.next() ?? "") ?? rate }
}
let mouth = Mouth(voice: name, rate: rate)
Thread.detachNewThread {
    while let line = readLine(strippingNewline: true) {
        guard let data = line.data(using: .utf8),
              let msg = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { continue }
        DispatchQueue.main.async { mouth.handle(msg) }
    }
    exit(0)
}
DispatchQueue.main.async {                          // load the voice now, so the first real line starts at once
    let u = AVSpeechUtterance(string: "\u{55EF}\u{FF0C}\u{597D}\u{7684}\u{3002}")   // silent warm-up line in the voice's language
    u.voice = mouth.voice
    u.volume = 0
    mouth.synth.speak(u)
    mouth.emit("ready", 0)
}
NSApplication.shared.setActivationPolicy(.prohibited)
RunLoop.main.run()

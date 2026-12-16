// SPDX-License-Identifier: MIT
// Echo-cancelling mic + speaker in one AVAudioEngine with Apple's voice processing (the FaceTime AEC):
// stdin = framed messages: 'A' + uint32 LE length + 24 kHz s16le mono PCM to play; 'F' + 0 = flush (barge-in)
// stdout = 16 kHz s16le mono mic audio with Tenth Legion's own voice removed, 1280-sample frames (80 ms)
// stderr = one-line JSON events: {"event":"ready"}, {"event":"error",...}
import AVFoundation
import Foundation

setvbuf(stdout, nil, _IOFBF, 1 << 16)
func event(_ s: String) { FileHandle.standardError.write((s + "\n").data(using: .utf8)!) }

let engine = AVAudioEngine()
let input = engine.inputNode
_ = engine.outputNode
_ = engine.mainMixerNode                                     // both nodes exist before voice processing is set up
let raw = CommandLine.arguments.contains("--raw")
let probe = CommandLine.arguments.contains("--levels")            // test only: no echo cancellation, for comparison
do { try input.setVoiceProcessingEnabled(!raw) } catch { event("{\"event\":\"error\",\"what\":\"vp \(error)\"}"); exit(2) }
if #available(macOS 14.0, *) {
    input.voiceProcessingOtherAudioDuckingConfiguration =
        AVAudioVoiceProcessingOtherAudioDuckingConfiguration(enableAdvancedDucking: false, duckingLevel: .min)
}
let player = AVAudioPlayerNode()
let playFmt = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: 24000, channels: 1, interleaved: false)!
engine.attach(player)
engine.connect(player, to: engine.mainMixerNode, format: playFmt)

let inFmt = input.outputFormat(forBus: 0)
let micFmt = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 16000, channels: 1, interleaved: true)!
let mono = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: inFmt.sampleRate, channels: 1, interleaved: false)!
let conv = AVAudioConverter(from: mono, to: micFmt)!
var pending = [Int16]()
let out = FileHandle.standardOutput

input.installTap(onBus: 0, bufferSize: 1024, format: inFmt) { buf, _ in
    let n = Int(buf.frameLength)
    guard n > 0, let m = AVAudioPCMBuffer(pcmFormat: mono, frameCapacity: AVAudioFrameCount(n)),
          let src = buf.floatChannelData else { return }
    m.frameLength = AVAudioFrameCount(n)
    if probe {                                               // test only: per-channel level to stderr
        let lv = (0..<Int(buf.format.channelCount)).map { c -> Float in
            var e: Float = 0; for i in 0..<n { e += src[c][i] * src[c][i] }; return (e / Float(n)).squareRoot() * 32768 }
        event("{\"lv\":\(lv.map { Int($0) })}")
    }
    memcpy(m.floatChannelData![0], src[0], n * 4)            // channel 0: the processed (echo-cancelled) mic
    let cap = AVAudioFrameCount(Double(n) * 16000 / inFmt.sampleRate + 32)
    guard let o = AVAudioPCMBuffer(pcmFormat: micFmt, frameCapacity: cap) else { return }
    var fed = false
    conv.convert(to: o, error: nil) { _, status in
        if fed { status.pointee = .noDataNow; return nil }
        fed = true; status.pointee = .haveData; return m
    }
    let p = o.int16ChannelData![0]
    pending.append(contentsOf: UnsafeBufferPointer(start: p, count: Int(o.frameLength)))
    while pending.count >= 1280 {
        let chunk = Array(pending[0..<1280]); pending.removeFirst(1280)
        chunk.withUnsafeBytes { out.write(Data($0)) }
    }
}

do { try engine.start() } catch { event("{\"event\":\"error\",\"what\":\"start \(error)\"}"); exit(3) }
player.play()
event("{\"event\":\"ready\",\"in_rate\":\(inFmt.sampleRate),\"in_ch\":\(inFmt.channelCount)}")

let stdin = FileHandle.standardInput
func readN(_ n: Int) -> Data? {
    var d = Data()
    while d.count < n {
        let c = stdin.readData(ofLength: n - d.count)
        if c.isEmpty { return nil }
        d.append(c)
    }
    return d
}
while let head = readN(5) {
    let kind = head[0]
    let len = Int(head[1]) | Int(head[2]) << 8 | Int(head[3]) << 16 | Int(head[4]) << 24
    guard let body = len > 0 ? readN(len) : Data() else { break }
    if kind == UInt8(ascii: "F") {
        player.stop(); player.play()
    } else if kind == UInt8(ascii: "A"), len >= 2 {
        let frames = len / 2
        guard let b = AVAudioPCMBuffer(pcmFormat: playFmt, frameCapacity: AVAudioFrameCount(frames)) else { continue }
        b.frameLength = AVAudioFrameCount(frames)
        let dst = b.floatChannelData![0]
        body.withUnsafeBytes { raw in
            let s = raw.bindMemory(to: Int16.self)
            for i in 0..<frames { dst[i] = Float(s[i]) / 32768 }
        }
        player.scheduleBuffer(b, completionHandler: nil)
    }
}
engine.stop()

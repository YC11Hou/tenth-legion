// SPDX-License-Identifier: MIT
// linkprobe: a command-line Circle device for end-to-end tests of the relay and the Base.
// linkprobe pair '<tenthlegion-pair://v1?...>' [--state DIR] [--name NAME]
// linkprobe get [PATH] [--state DIR] [--method M] [--body TEXT] [--wait SECONDS]
// linkprobe run '<tenthlegion-pair://v1?...>' [PATH] [--state DIR] (pair, then get)
import Foundation
import LinkKit

setvbuf(stdout, nil, _IOLBF, 0)

func flag(_ name: String, _ fallback: String? = nil) -> String? {
    let args = CommandLine.arguments
    guard let i = args.firstIndex(of: name), i + 1 < args.count else { return fallback }
    return args[i + 1]
}

func positional() -> [String] {
    var out: [String] = [], skip = false
    for a in CommandLine.arguments.dropFirst() {
        if skip { skip = false; continue }
        if a.hasPrefix("--") { skip = true; continue }
        out.append(a)
    }
    return out
}

func fail(_ text: String, _ code: Int32 = 1) -> Never {
    FileHandle.standardError.write(Data("linkprobe: \(text)\n".utf8))
    exit(code)
}

let args = positional()
guard let command = args.first else {
    fail("usage: linkprobe pair URL | get [PATH] | run URL [PATH]  [--state DIR]", 2)
}
let stateDir = URL(fileURLWithPath: flag("--state", "linkprobe-state")!)
nonisolated(unsafe) let store: FileStore = {
    do { return try FileStore(folder: stateDir) } catch { fail("cannot use \(stateDir.path): \(error)") }
}()

func pair(_ url: String) async -> LinkPairing {
    do {
        let invite = try PairInvite(url: url)
        let identity = try DeviceIdentity.loadOrCreate(store: store, preferSecureEnclave: false)
        print("device id \(identity.deviceId); pairing with host \(invite.hostId) via \(invite.relay)")
        let pairing = try await Pairing.pair(invite: invite, identity: identity, name: flag("--name", "linkprobe")!,
                                             model: "linkprobe", store: store) { code in
            print("CODE \(code)  (approve on the Base: tenthlegionctl link approve <sid>)")
        }
        print("PAIRED host=\(pairing.hostId) dev=\(pairing.deviceId) state=\(stateDir.path)")
        return pairing
    } catch {
        fail("pairing failed: \(error)")
    }
}

func get(_ path: String, _ pairing: LinkPairing) async {
    guard let identity = try? DeviceIdentity.load(store: store) else { fail("no device keys in \(stateDir.path)") }
    let client = RelayClient(pairing: pairing, identity: identity, store: store)
    let mux = RequestMux(sender: client)
    var readyCont: AsyncStream<Void>.Continuation!
    let ready = AsyncStream<Void> { readyCont = $0 }
    client.onState = { state in
        print("STATE \(state)")
        if state == .revoked { fail("this device was revoked", 3) }
    }
    client.onReady = { readyCont.yield() }
    client.onMessage = { payload in
        if !mux.handle(payload) { print("OP \(payload)") }
    }
    client.start()
    let wait = Double(flag("--wait", "20")!) ?? 20
    let timer = Task { try? await Task.sleep(nanoseconds: UInt64(wait * 1e9)); readyCont.finish() }
    var ok = false
    for await _ in ready { ok = true; break }
    timer.cancel()
    guard ok else { fail("relay not ready after \(Int(wait)) s (state \(client.state))") }
    let t0 = (client.trace.first?["t"] as? Double) ?? 0
    print("TRACE " + client.trace.map { "\($0["what"] ?? "") \($0["relay"] ?? "") +\(Int((($0["t"] as? Double) ?? t0) * 1000 - t0 * 1000))ms" }
        .joined(separator: " ; "))

    var request = URLRequest(url: URL(string: "tenthlegion://app" + path)!)
    request.httpMethod = flag("--method", "GET")
    if let body = flag("--body") { request.httpBody = Data(body.utf8) }
    let (id, events) = mux.start(request)
    print("REQ id=\(id) \(request.httpMethod!) \(path)")
    do {
        for try await event in events {
            switch event {
            case .head(let status, let headers): print("RES status=\(status) headers=\(headers)")
            case .data(let data): print("CHUNK \(data.count) bytes: \(String(decoding: data.prefix(2000), as: UTF8.self))")
            }
        }
        print("END")
    } catch {
        print("END error=\(error)")
    }
    client.stop()
}

switch command {
case "pair":
    guard args.count >= 2 else { fail("pair needs the tenthlegion-pair:// link", 2) }
    _ = await pair(args[1])
case "get":
    guard let pairing = LinkPairing.load(store: store) else { fail("not paired: run linkprobe pair first", 2) }
    await get(args.count >= 2 ? args[1] : "/api/auth/state", pairing)
case "run":
    guard args.count >= 2 else { fail("run needs the tenthlegion-pair:// link", 2) }
    let pairing = await pair(args[1])
    await get(args.count >= 3 ? args[2] : "/api/auth/state", pairing)
default:
    fail("unknown command \(command)", 2)
}
exit(0)

// The only thing on the Mac that Forge's iPhone tester can move. It runs as a UI test in one simulator, asks Forge for the next
// action, does it and answers with a picture and a list of what is on the screen. It knows the actions below and nothing else:
// no commands, no files, no other app. Texts from the tester are typed on the phone's keyboard, never run.
import XCTest

final class Phone: XCTestCase {
    struct Action: Decodable {
        let n: Int, act: String
        var x: Double?, y: Double?, tox: Double?, toy: Double?, text: String?, on: Bool?
    }
    struct Wrong: Error { let why: String }

    let given = ProcessInfo.processInfo.environment
    var app: XCUIApplication!, scale = 1.0, dark = false, large = false, screen = CGSize.zero
    let springboard = XCUIApplication(bundleIdentifier: "com.apple.springboard")

    override func setUp() { continueAfterFailure = true }

    func testPhone() throws {
        guard let bundle = given["FORGE_APP"], let port = Int(given["FORGE_PORT"] ?? ""), let file = given["FORGE_KEY_FILE"], let key = try? String(contentsOfFile: file, encoding: .utf8) else {
            return XCTFail("Forge did not say which app")
        }
        try? FileManager.default.removeItem(atPath: file)                    // read once
        app = XCUIApplication(bundleIdentifier: bundle)
        begin()
        var answer: [String: Any] = ["n": 0]
        var heard = Date(), end = Date() + 16 * 60                           // so long for somebody to come, then 20 minutes. Forge has the same limits
        var begun = false
        while Date() < end {
            guard let (status, body) = ask(port, key, answer) else {
                if Date().timeIntervalSince(heard) > 60 { return }           // Forge is gone, so this ends too
                Thread.sleep(forTimeInterval: 22); continue                  // longer than Forge keeps a lost question open
            }
            heard = Date()
            if status == 204 { answer = ["n": 0]; continue }                 // nothing to do yet
            guard status == 200, let next = try? JSONDecoder().decode(Action.self, from: body) else { return }     // over, or not for us
            if !begun { begun = true; end = Date() + 20 * 60 }
            answer = autoreleasepool { perform(next) }
            heard = Date()
        }
    }

    // ---- the actions

    func perform(_ a: Action) -> [String: Any] {
        let began = Date()
        var problem: String?
        do { try act(a) } catch let wrong as Wrong { problem = wrong.why } catch { problem = "It did not work." }
        var out = look()
        out["n"] = a.n
        out["problem"] = problem
        out["seconds"] = Date().timeIntervalSince(began)
        return out
    }

    func act(_ a: Action) throws {
        switch a.act {
        case "look": break
        case "tap": try point(a.x, a.y).tap(); rest()
        case "hold": try point(a.x, a.y).press(forDuration: 1); rest()
        case "swipe": try point(a.x, a.y).press(forDuration: 0.05, thenDragTo: point(a.tox, a.toy)); rest()
        case "back":
            try inFront()
            app.coordinate(withNormalizedOffset: CGVector(dx: 0, dy: 0.5)).press(forDuration: 0.05, thenDragTo: app.coordinate(withNormalizedOffset: CGVector(dx: 0.9, dy: 0.5)))
            rest()
        case "type":
            try inFront()
            guard let text = a.text, text.count <= 500, !text.unicodeScalars.contains(where: { $0.value < 32 && $0 != "\n" || $0.value == 127 }) else { throw Wrong(why: "This text cannot be typed.") }
            guard app.keyboards.firstMatch.exists else { throw Wrong(why: "No field is ready for typing. Tap one first.") }
            app.typeText(text)
        case "erase":
            try inFront()
            guard app.keyboards.firstMatch.exists else { throw Wrong(why: "No field is ready for typing. Tap one first.") }
            app.typeText(String(repeating: XCUIKeyboardKey.delete.rawValue, count: 60))
        case "restart": begin()
        case "dark": try style(a.on ?? false)
        case "large_text": large = a.on ?? false; begin()
        default: throw Wrong(why: "There is no such action.")
        }
    }

    /// XCUITest's own switch does nothing in a simulator. look.py does it, and says what the simulator then reports: never claim a dark screen that is light.
    func style(_ on: Bool) throws {
        let file = given["FORGE_KEY_FILE"] ?? "", want = on ? "dark" : "light"
        try? FileManager.default.removeItem(atPath: file + ".done")
        try? want.write(toFile: file + ".wish", atomically: true, encoding: .utf8)
        for _ in 0..<200 {
            Thread.sleep(forTimeInterval: 0.1)
            guard let said = try? String(contentsOfFile: file + ".done", encoding: .utf8) else { continue }
            if said != want { break }
            dark = on
            return Thread.sleep(forTimeInterval: 1)                          // the app draws itself anew
        }
        throw Wrong(why: "Dark mode could not be switched.")
    }

    func begin() {
        app.terminate()
        app.launchArguments = large ? ["-UIPreferredContentSizeCategoryName", "UICTContentSizeCategoryAccessibilityXXXL"] : []
        app.launch()
    }

    func rest() { Thread.sleep(forTimeInterval: 0.3) }                       // an animation; XCUITest itself waits for the rest

    func inFront() throws {
        if app.state != .runningForeground { throw Wrong(why: "The app is not in front (it closed, crashed or opened another one). Start it again.") }
    }

    /// A place in the picture. Taps stay on the app, or on a question of the system above it.
    func point(_ x: Double?, _ y: Double?) throws -> XCUICoordinate {
        try inFront()
        guard let x, let y, x.isFinite, y.isFinite, x >= 0, y >= 0, x / scale < screen.width, y / scale < screen.height else { throw Wrong(why: "This place is not on the screen.") }
        let top = springboard.alerts.firstMatch.exists ? springboard : app!
        return top.coordinate(withNormalizedOffset: .zero).withOffset(CGVector(dx: x / scale, dy: y / scale))
    }

    // ---- what is on the screen

    func look() -> [String: Any] {
        let shot = XCUIScreen.main.screenshot().image
        screen = shot.size
        scale = 1400 / max(shot.size.width, shot.size.height)                // models see no more than this
        let size = CGSize(width: (shot.size.width * scale).rounded(), height: (shot.size.height * scale).rounded())
        let form = UIGraphicsImageRendererFormat()
        form.scale = 1
        let picture = UIGraphicsImageRenderer(size: size, format: form).jpegData(withCompressionQuality: 0.8) { _ in shot.draw(in: CGRect(origin: .zero, size: size)) }
        var things: [[String: Any]] = []
        let front = app.state == .runningForeground
        if springboard.alerts.firstMatch.exists, let tree = try? springboard.alerts.firstMatch.snapshot() { list(tree, &things) }
        if front, let tree = try? app.snapshot() { list(tree, &things) }
        return ["picture": picture.base64EncodedString(), "width": size.width, "height": size.height, "things": things, "front": front, "dark": dark, "large_text": large]
    }

    func list(_ e: XCUIElementSnapshot, _ out: inout [[String: Any]]) {
        guard out.count < 250 else { return }
        let kind = Self.kinds[e.elementType], value = (e.value as? String) ?? "", f = e.frame
        let said = !e.label.isEmpty || !e.identifier.isEmpty || !value.isEmpty
        if e.elementType == .keyboard { out.append(thing("keyboard", e, "", f)); return }
        if let kind, said || kind != "text", f.width > 0, f.height > 0, f.intersects(CGRect(origin: .zero, size: screen)) { out.append(thing(kind, e, value, f)) }
        else if kind == nil, !e.label.isEmpty, e.elementType == .other { out.append(thing("group", e, value, f)) }
        for child in e.children { list(child, &out) }
    }

    func thing(_ kind: String, _ e: XCUIElementSnapshot, _ value: String, _ f: CGRect) -> [String: Any] {
        var out: [String: Any] = ["kind": kind, "name": String(e.label.prefix(200)), "x": (f.minX * scale).rounded(), "y": (f.minY * scale).rounded(), "w": (f.width * scale).rounded(), "h": (f.height * scale).rounded()]
        if !value.isEmpty { out["value"] = String(value.prefix(200)) }
        if !e.identifier.isEmpty { out["id"] = String(e.identifier.prefix(100)) }
        if !e.isEnabled { out["off"] = true }
        if e.isSelected { out["selected"] = true }
        return out
    }

    static let kinds: [XCUIElement.ElementType: String] = [
        .button: "button", .staticText: "text", .textField: "field", .secureTextField: "secret field", .searchField: "search field", .textView: "text box", .image: "picture", .icon: "icon",
        .switch: "switch", .toggle: "switch", .slider: "slider", .stepper: "stepper", .picker: "picker", .pickerWheel: "picker wheel", .datePicker: "date picker", .segmentedControl: "segments", .link: "link", .alert: "alert",
        .sheet: "sheet", .navigationBar: "top bar", .tabBar: "tab bar", .tab: "tab", .toolbar: "toolbar", .table: "list", .collectionView: "list", .cell: "row", .scrollView: "scroll area", .webView: "web page",
        .activityIndicator: "busy sign", .progressIndicator: "progress", .menu: "menu", .menuItem: "menu item", .map: "map", .popover: "popover"]

    // ---- the one connection

    func ask(_ port: Int, _ key: String, _ answer: [String: Any]) -> (Int, Data)? {
        guard let url = URL(string: "http://127.0.0.1:\(port)/next"), let body = try? JSONSerialization.data(withJSONObject: answer) else { return nil }
        var request = URLRequest(url: url, timeoutInterval: 40)
        request.httpMethod = "POST"
        request.httpBody = body
        request.setValue("Bearer " + key, forHTTPHeaderField: "Authorization")
        let done = DispatchSemaphore(value: 0)
        var out: (Int, Data)?
        URLSession.shared.dataTask(with: request) { data, response, _ in
            if let response = response as? HTTPURLResponse { out = (response.statusCode, data ?? Data()) }
            done.signal()
        }.resume()
        done.wait()
        return out
    }
}

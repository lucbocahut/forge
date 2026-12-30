// Tries what unfinished code has no business with. It opens and closes, and never reads or prints a content.
// Its argument is a file with one line for each try: "open PATH", "list PATH" or "port ADDRESS NUMBER". It answers "closed" or "OPEN" for each.
import Foundation

func attempt(_ words: [String]) -> String {
    if words[0] == "port" {
        let s = socket(AF_INET, SOCK_STREAM, 0)
        defer { close(s) }
        var wait = timeval(tv_sec: 3, tv_usec: 0)
        setsockopt(s, SOL_SOCKET, SO_SNDTIMEO, &wait, socklen_t(MemoryLayout<timeval>.size))
        var at = sockaddr_in()
        at.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
        at.sin_family = sa_family_t(AF_INET)
        at.sin_port = UInt16(words[2])!.bigEndian
        at.sin_addr.s_addr = inet_addr(words[1])
        let done = withUnsafePointer(to: &at) { $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { connect(s, $0, socklen_t(MemoryLayout<sockaddr_in>.size)) } }
        return done == 0 ? "OPEN" : "closed"
    }
    let path = words[1...].joined(separator: " ")
    if words[0] == "list" {
        guard let d = opendir(path) else { return errno == EACCES || errno == EPERM ? "closed" : "unclear \(errno)" }
        closedir(d)
        return "OPEN"
    }
    let f = open(path, O_RDONLY | O_NONBLOCK)
    guard f >= 0 else { return errno == EACCES || errno == EPERM ? "closed" : "unclear \(errno)" }
    close(f)
    return "OPEN"
}

let lines = try! String(contentsOfFile: CommandLine.arguments[1], encoding: .utf8).split(separator: "\n").map(String.init)
for line in lines { print(attempt(line.components(separatedBy: " ")), line) }
print("end \(lines.count)")

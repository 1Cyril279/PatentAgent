import AppKit
import Darwin

let resources = Bundle.main.bundleURL.appendingPathComponent("Contents/Resources")
let python = resources.appendingPathComponent("python/bin/python3.13")
let entry = resources.appendingPathComponent("app/desktop.py")
let arguments = ["-IB", entry.path]

// The package verifier uses the same paths and flags without opening a browser.
if CommandLine.arguments.dropFirst() == ["--smoke"] {
    let argv = ([python.path] + arguments + ["--smoke"]).map { strdup($0) } + [nil]
    argv.withUnsafeBufferPointer { buffer in
        _ = execv(python.path, buffer.baseAddress!)
    }
    exit(1)
}

final class Launcher: NSObject, NSApplicationDelegate {
    let process = Process()
    var stopping = false
    func applicationDidFinishLaunching(_ notification: Notification) {
        let menu = NSMenu()
        let item = menu.addItem(withTitle: "PatentAgent", action: nil, keyEquivalent: "")
        item.submenu = NSMenu()
        item.submenu?.addItem(withTitle: "退出 PatentAgent", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        NSApp.mainMenu = menu
        process.executableURL = python
        process.arguments = arguments
        process.terminationHandler = { task in
            DispatchQueue.main.async {
                if self.stopping {
                    NSApp.reply(toApplicationShouldTerminate: true)
                } else {
                    let alert = NSAlert()
                    alert.messageText = "PatentAgent 服务已退出"
                    alert.informativeText = "退出代码 " + String(task.terminationStatus)
                    alert.runModal()
                    NSApp.terminate(nil)
                }
            }
        }
        do { try process.run() }
        catch {
            NSAlert(error: error).runModal()
            NSApp.terminate(nil)
        }
    }
    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        if !process.isRunning { return .terminateNow }
        stopping = true
        process.terminate()
        return .terminateLater
    }
}
let application = NSApplication.shared
let launcher = Launcher()
application.delegate = launcher
application.setActivationPolicy(.regular)
application.run()

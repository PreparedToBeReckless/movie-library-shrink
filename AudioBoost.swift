import AppKit

final class DropView: NSView {
    var onDrop: ((URL) -> Void)?
    private var highlighted = false

    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        registerForDraggedTypes([.fileURL])
    }

    required init?(coder: NSCoder) {
        nil
    }

    override func draw(_ dirtyRect: NSRect) {
        NSColor.windowBackgroundColor.setFill()
        dirtyRect.fill()
        let box = bounds.insetBy(dx: 16, dy: 16)
        let path = NSBezierPath(roundedRect: box, xRadius: 14, yRadius: 14)
        NSColor.controlAccentColor.withAlphaComponent(highlighted ? 0.28 : 0.12).setFill()
        path.fill()
        NSColor.controlAccentColor.withAlphaComponent(highlighted ? 1 : 0.45).setStroke()
        path.lineWidth = 2
        path.stroke()
    }

    override func draggingEntered(_ sender: NSDraggingInfo) -> NSDragOperation {
        highlighted = true
        needsDisplay = true
        return .copy
    }

    override func draggingExited(_ sender: NSDraggingInfo?) {
        highlighted = false
        needsDisplay = true
    }

    override func performDragOperation(_ sender: NSDraggingInfo) -> Bool {
        highlighted = false
        needsDisplay = true
        guard
            let urls = sender.draggingPasteboard.readObjects(
                forClasses: [NSURL.self],
                options: [.urlReadingFileURLsOnly: true]
            ) as? [URL],
            let url = urls.first
        else { return false }
        var isDir: ObjCBool = false
        guard FileManager.default.fileExists(atPath: url.path, isDirectory: &isDir), isDir.boolValue else {
            return false
        }
        onDrop?(url)
        return true
    }
}

final class JobBar {
    let title = NSTextField(wrappingLabelWithString: "")
    let bar = NSProgressIndicator()
    let column: NSStackView

    init() {
        title.font = .systemFont(ofSize: 12)
        title.alignment = .center
        title.maximumNumberOfLines = 2
        title.lineBreakMode = .byTruncatingMiddle
        title.preferredMaxLayoutWidth = 460
        title.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        bar.minValue = 0
        bar.maxValue = 1
        bar.doubleValue = 0
        bar.isIndeterminate = false
        column = NSStackView(views: [title, bar])
        column.orientation = .vertical
        column.alignment = .centerX
        column.spacing = 4
        column.translatesAutoresizingMaskIntoConstraints = false
        column.isHidden = true
    }
}

final class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate {
    let window = NSWindow(
        contentRect: NSRect(x: 0, y: 0, width: 540, height: 460),
        styleMask: [.titled, .closable, .miniaturizable],
        backing: .buffered,
        defer: false
    )
    let titleLabel = NSTextField(labelWithString: "Drop a movie folder")
    let detailLabel = NSTextField(wrappingLabelWithString: "")
    let statusLabel = NSTextField(labelWithString: "Nothing running")
    let progress = NSProgressIndicator()
    let jobBars = [JobBar(), JobBar(), JobBar()]
    var windowContentHeight: CGFloat = 460
    let jobChecks = [
        NSButton(checkboxWithTitle: "1 at a time", target: nil, action: nil),
        NSButton(checkboxWithTitle: "2 at a time", target: nil, action: nil),
        NSButton(checkboxWithTitle: "3 at a time", target: nil, action: nil),
    ]
    let cleanupCheck = NSButton(checkboxWithTitle: "Delete the original files when finished", target: nil, action: nil)
    let hdCheck = NSButton(checkboxWithTitle: "1080p · 4 GB per 100 min", target: nil, action: nil)
    let stripCheck = NSButton(checkboxWithTitle: "Strip all audio except boosted stereo", target: nil, action: nil)
    var running = false
    var quitting = false
    var lineBuffer = ""
    var job: Process?

    func applicationDidFinishLaunching(_ notification: Notification) {
        let drop = DropView()
        drop.onDrop = { [weak self] url in
            self?.start(url)
        }

        titleLabel.font = .systemFont(ofSize: 22, weight: .semibold)
        titleLabel.alignment = .center
        detailLabel.stringValue = blurb()
        detailLabel.font = .systemFont(ofSize: 12)
        detailLabel.textColor = .secondaryLabelColor
        detailLabel.alignment = .center
        detailLabel.maximumNumberOfLines = 5
        statusLabel.font = .systemFont(ofSize: 13)
        statusLabel.alignment = .center
        statusLabel.lineBreakMode = .byWordWrapping
        statusLabel.maximumNumberOfLines = 2
        progress.minValue = 0
        progress.maxValue = 1
        progress.doubleValue = 0
        progress.isIndeterminate = false

        for (index, check) in jobChecks.enumerated() {
            check.target = self
            check.action = #selector(chooseJobs(_:))
            check.font = .systemFont(ofSize: 13)
            check.tag = index + 1
            check.toolTip = "Only one of these stays on. More at once uses more of the computer."
        }
        cleanupCheck.target = self
        cleanupCheck.action = #selector(saveOptions)
        cleanupCheck.font = .systemFont(ofSize: 13)
        cleanupCheck.toolTip = "On removes the dropped movie after its new file is written. Movies that are already done are moved either way."
        hdCheck.target = self
        hdCheck.action = #selector(saveOptions)
        hdCheck.font = .systemFont(ofSize: 13)
        hdCheck.toolTip = "Off keeps 720p at 2 GB per 100 min. On uses a 1920x1080 frame at 4 GB per 100 min."
        stripCheck.target = self
        stripCheck.action = #selector(saveOptions)
        stripCheck.font = .systemFont(ofSize: 13)
        stripCheck.toolTip = "On keeps only the boosted stereo track. Off also keeps the other audio tracks."
        loadOptions()

        let jobs = NSStackView(views: jobChecks)
        jobs.orientation = .horizontal
        jobs.alignment = .centerY
        jobs.spacing = 16
        var optionViews: [NSView] = [jobs]
        if compressMode {
            optionViews.append(hdCheck)
            optionViews.append(stripCheck)
        }
        optionViews.append(cleanupCheck)
        let options = NSStackView(views: optionViews)
        options.orientation = .vertical
        options.alignment = .leading
        options.spacing = 6
        options.translatesAutoresizingMaskIntoConstraints = false

        let stack = NSStackView(views: [titleLabel, detailLabel, options, jobBars[0].column, jobBars[1].column, jobBars[2].column, progress, statusLabel])
        stack.orientation = .vertical
        stack.alignment = .centerX
        stack.spacing = 14
        stack.translatesAutoresizingMaskIntoConstraints = false

        drop.addSubview(stack)
        window.contentView = drop
        NSLayoutConstraint.activate([
            stack.leadingAnchor.constraint(equalTo: drop.leadingAnchor, constant: 36),
            stack.trailingAnchor.constraint(equalTo: drop.trailingAnchor, constant: -36),
            stack.centerYAnchor.constraint(equalTo: drop.centerYAnchor),
            titleLabel.widthAnchor.constraint(equalTo: stack.widthAnchor),
            detailLabel.widthAnchor.constraint(equalTo: stack.widthAnchor),
            options.widthAnchor.constraint(equalTo: stack.widthAnchor),
            statusLabel.widthAnchor.constraint(equalTo: stack.widthAnchor),
            progress.widthAnchor.constraint(equalTo: stack.widthAnchor),
            jobBars[0].column.widthAnchor.constraint(equalTo: stack.widthAnchor),
            jobBars[1].column.widthAnchor.constraint(equalTo: stack.widthAnchor),
            jobBars[2].column.widthAnchor.constraint(equalTo: stack.widthAnchor),
            jobBars[0].bar.widthAnchor.constraint(equalTo: jobBars[0].column.widthAnchor),
            jobBars[1].bar.widthAnchor.constraint(equalTo: jobBars[1].column.widthAnchor),
            jobBars[2].bar.widthAnchor.constraint(equalTo: jobBars[2].column.widthAnchor),
        ])

        if compressMode {
            windowContentHeight = 520
            window.setContentSize(NSSize(width: 540, height: 520))
        }
        window.title = appName
        window.delegate = self
        window.center()
        installMenu()
        if ffmpegURL() == nil {
            statusLabel.stringValue = "Encoder tools are missing from this app"
        }
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    func installMenu() {
        let main = NSMenu()
        let appItem = NSMenuItem()
        main.addItem(appItem)
        let appMenu = NSMenu()
        appMenu.addItem(
            NSMenuItem(title: "Encoders…", action: #selector(showEncoders(_:)), keyEquivalent: "")
        )
        appMenu.addItem(.separator())
        appMenu.addItem(
            NSMenuItem(title: "Quit \(appName)", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        )
        appItem.submenu = appMenu
        NSApp.mainMenu = main
        NSApp.windowsMenu = nil
    }

    @objc func showEncoders(_ sender: Any?) {
        let alert = NSAlert()
        alert.messageText = "Encoders in this app"
        alert.informativeText = encoderReport()
        alert.runModal()
    }

    func encoderReport() -> String {
        guard let ffmpeg = ffmpegURL() else {
            return "This copy of the app does not contain its encoder tools."
        }
        let process = Process()
        process.executableURL = ffmpeg
        process.arguments = ["-hide_banner", "-encoders"]
        let pipe = Pipe()
        process.standardOutput = pipe
        process.standardError = pipe
        do {
            try process.run()
            process.waitUntilExit()
        } catch {
            return "The encoder tools are inside the app, but they could not be started."
        }
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        let text = String(data: data, encoding: .utf8) ?? ""
        let tokens = Set(text.split(whereSeparator: { $0.isWhitespace }).map(String.init))
        let wanted = [
            ("hevc_videotoolbox", "HEVC VideoToolbox"),
            ("libx265", "x265"),
            ("h264_videotoolbox", "H.264 VideoToolbox"),
            ("libx264", "x264"),
            ("aac_at", "Apple AudioToolbox AAC"),
            ("aac", "AAC"),
        ]
        let lines = wanted.map { name, label in
            tokens.contains(name) ? label : "\(label) is missing"
        }
        let sox = resampleUsesSoxr(ffmpeg) ? "\n\nStereo audio is resampled with Soxr." : ""
        let zimg = usesZscale(ffmpeg) ? "\nThe 720p picture fit uses zimg." : ""
        return "These are stored inside the app. A real shrink uses two-pass x265. Hardware HEVC is the backup. Another Mac does not need a separate install.\n\n" + lines.joined(separator: "\n") + sox + zimg
    }

    func resampleUsesSoxr(_ ffmpeg: URL) -> Bool {
        let process = Process()
        process.executableURL = ffmpeg
        process.arguments = ["-hide_banner", "-h", "filter=aresample"]
        let pipe = Pipe()
        process.standardOutput = pipe
        process.standardError = pipe
        do {
            try process.run()
            process.waitUntilExit()
        } catch {
            return false
        }
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        let text = String(data: data, encoding: .utf8) ?? ""
        return text.contains("soxr")
    }

    func usesZscale(_ ffmpeg: URL) -> Bool {
        let process = Process()
        process.executableURL = ffmpeg
        process.arguments = ["-hide_banner", "-filters"]
        let pipe = Pipe()
        process.standardOutput = pipe
        process.standardError = pipe
        do {
            try process.run()
            process.waitUntilExit()
        } catch {
            return false
        }
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        let text = String(data: data, encoding: .utf8) ?? ""
        return text.split(whereSeparator: { $0.isWhitespace }).contains("zscale")
    }

    func application(_ application: NSApplication, open urls: [URL]) {
        guard let url = urls.first else { return }
        start(url)
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        true
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        stopJob()
        return .terminateNow
    }

    func windowWillClose(_ notification: Notification) {
        guard !quitting else { return }
        quitting = true
        stopJob()
        NSApp.terminate(nil)
    }

    func stopJob() {
        guard let job, job.isRunning else { return }
        let pid = job.processIdentifier
        let killer = Process()
        killer.executableURL = URL(fileURLWithPath: "/usr/bin/pkill")
        killer.arguments = ["-KILL", "-P", String(pid)]
        try? killer.run()
        killer.waitUntilExit()
        kill(pid, SIGKILL)
        self.job = nil
    }

    func start(_ url: URL) {
        guard !running else { return }
        running = true
        lineBuffer = ""
        resetBars()
        progress.doubleValue = 0
        titleLabel.stringValue = url.lastPathComponent
        statusLabel.stringValue = "Scanning…"
        setChecksEnabled(false)
        cleanupCheck.isEnabled = false
        hdCheck.isEnabled = false
        stripCheck.isEnabled = false

        let process = Process()
        job = process
        process.executableURL = pythonURL()
        var arguments = [engineURL().path, url.path]
        if compressMode {
            arguments.append("--compress")
            if hdCheck.state == .on {
                arguments.append("--1080")
            }
            if stripCheck.state != .on {
                arguments.append("--keep-audio")
            }
        }
        arguments.append("--jobs")
        arguments.append(String(selectedJobs()))
        if cleanupCheck.state != .on {
            arguments.append("--keep")
        }
        process.arguments = arguments
        var env = ProcessInfo.processInfo.environment
        env.removeValue(forKey: "PYTHONPATH")
        env.removeValue(forKey: "PYTHONHOME")
        env["PYTHONNOUSERSITE"] = "1"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        process.environment = env
        let pipe = Pipe()
        process.standardOutput = pipe
        process.standardError = pipe
        pipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            guard !data.isEmpty, let text = String(data: data, encoding: .utf8) else { return }
            DispatchQueue.main.async {
                self?.consume(text)
            }
        }
        process.terminationHandler = { [weak self] proc in
            DispatchQueue.main.async {
                guard let self else { return }
                self.running = false
                self.setChecksEnabled(true)
                self.cleanupCheck.isEnabled = true
                self.hdCheck.isEnabled = true
                self.stripCheck.isEnabled = true
                self.resetBars()
                if proc.terminationStatus != 0 && !self.statusLabel.stringValue.hasPrefix("Done") {
                    if self.statusLabel.stringValue == "Scanning…" {
                        self.statusLabel.stringValue = "Stopped before it finished"
                    }
                }
            }
        }
        do {
            try process.run()
        } catch {
            running = false
            setChecksEnabled(true)
            cleanupCheck.isEnabled = true
            hdCheck.isEnabled = true
            stripCheck.isEnabled = true
            statusLabel.stringValue = "Could not start"
        }
    }

    func setChecksEnabled(_ enabled: Bool) {
        for check in jobChecks {
            check.isEnabled = enabled
        }
    }

    func selectedJobs() -> Int {
        for check in jobChecks where check.state == .on {
            return check.tag
        }
        return 1
    }

    func showJobs(_ count: Int) {
        let chosen = min(3, max(1, count))
        for check in jobChecks {
            check.state = check.tag == chosen ? .on : .off
        }
    }

    func loadOptions() {
        let defaults = UserDefaults.standard
        if defaults.object(forKey: "processJobs") != nil {
            showJobs(defaults.integer(forKey: "processJobs"))
        } else if defaults.bool(forKey: "processThree") {
            showJobs(3)
        } else {
            showJobs(1)
        }
        if defaults.object(forKey: "deleteOriginals") == nil {
            cleanupCheck.state = .on
        } else {
            cleanupCheck.state = defaults.bool(forKey: "deleteOriginals") ? .on : .off
        }
        hdCheck.state = defaults.bool(forKey: "compress1080") ? .on : .off
        if defaults.object(forKey: "stripAudio") == nil {
            stripCheck.state = .on
        } else {
            stripCheck.state = defaults.bool(forKey: "stripAudio") ? .on : .off
        }
    }

    @objc func chooseJobs(_ sender: NSButton) {
        // One choice stays on. Clicking the one that is already on leaves it on.
        showJobs(sender.tag)
        saveOptions()
    }

    @objc func saveOptions() {
        UserDefaults.standard.set(selectedJobs(), forKey: "processJobs")
        UserDefaults.standard.set(cleanupCheck.state == .on, forKey: "deleteOriginals")
        UserDefaults.standard.set(hdCheck.state == .on, forKey: "compress1080")
        UserDefaults.standard.set(stripCheck.state == .on, forKey: "stripAudio")
    }

    func consume(_ chunk: String) {
        lineBuffer += chunk
        let parts = lineBuffer.split(separator: "\n", omittingEmptySubsequences: false).map(String.init)
        guard parts.count > 1 else { return }
        lineBuffer = parts.last ?? ""
        for text in parts.dropLast() where !text.isEmpty {
            apply(text)
        }
    }

    func apply(_ text: String) {
        if text.hasPrefix("COUNT ") {
            statusLabel.stringValue = "Found \(text.dropFirst(6)) movies"
        } else if text.hasPrefix("ITEM ") {
            let parts = text.split(separator: " ", maxSplits: 3).map(String.init)
            if parts.count >= 3, let index = Double(parts[1]), let total = Double(parts[2]), total > 0 {
                let name = parts.count > 3 ? parts[3] : ""
                statusLabel.stringValue = "\(Int(index)) of \(Int(total))   \(name)"
            }
        } else if text.hasPrefix("PHASE ") {
            statusLabel.stringValue = String(text.dropFirst(6))
        } else if text.hasPrefix("OVERALL ") {
            detailLabel.stringValue = String(text.dropFirst(8))
        } else if text.hasPrefix("FRAC "), let frac = Double(text.dropFirst(5)) {
            progress.doubleValue = min(1, max(0, frac))
        } else if text.hasPrefix("BAR ") {
            applyBar(String(text.dropFirst(4)))
        } else if text.hasPrefix("FAIL ") || text.hasPrefix("FATAL") {
            statusLabel.stringValue = text
        } else if text.hasPrefix("DONE ") {
            resetBars()
            progress.doubleValue = 1
            titleLabel.stringValue = "Drop a movie folder"
            detailLabel.stringValue = blurb()
            statusLabel.stringValue = doneText(text)
        }
    }

    func applyBar(_ body: String) {
        let parts = body.split(separator: " ", maxSplits: 2, omittingEmptySubsequences: true).map(String.init)
        guard parts.count >= 2, let index = Int(parts[0]), index >= 1, index <= jobBars.count else { return }
        let slot = jobBars[index - 1]
        if parts[1] == "hide" {
            slot.column.isHidden = true
            slot.bar.doubleValue = 0
            slot.title.stringValue = ""
            fitBars()
            return
        }
        guard parts.count == 3, let frac = Double(parts[1]) else { return }
        slot.column.isHidden = false
        slot.bar.doubleValue = min(1, max(0, frac))
        slot.title.stringValue = parts[2]
        fitBars()
    }

    func resetBars() {
        for slot in jobBars {
            slot.column.isHidden = true
            slot.bar.doubleValue = 0
            slot.title.stringValue = ""
        }
        progress.isHidden = false
        fitBars()
    }

    func fitBars() {
        let shown = jobBars.filter { !$0.column.isHidden }.count
        progress.isHidden = shown > 0
        let base: CGFloat = compressMode ? 520 : 460
        let height: CGFloat = shown > 1 ? base + 40 + CGFloat(shown - 1) * 46 : base
        guard abs(windowContentHeight - height) > 0.5 else { return }
        windowContentHeight = height
        window.setContentSize(NSSize(width: 540, height: height))
    }

    func doneText(_ line: String) -> String {
        var boosted = "0"
        var skipped = "0"
        var failed = "0"
        for part in line.split(separator: " ") {
            let pair = part.split(separator: "=", maxSplits: 1).map(String.init)
            guard pair.count == 2 else { continue }
            if pair[0] == "boosted" { boosted = pair[1] }
            if pair[0] == "skipped" { skipped = pair[1] }
            if pair[0] == "failed" { failed = pair[1] }
        }
        return "Done. \(boosted) boosted, \(skipped) skipped, \(failed) failed."
    }

    var compressMode: Bool {
        Bundle.main.bundleIdentifier?.lowercased().contains("compress") == true
    }

    var appName: String {
        compressMode ? "AudioBoost Compress" : "AudioBoost"
    }

    func blurb() -> String {
        if compressMode {
            return "One file per movie lands in a Processed folder next to the folder you drop. The picture keeps its shape and fills a standard 1280x720 frame. A movie of 1 hour 40 minutes lands around 2 GB, and a longer movie runs larger. English subtitles stay selectable and off. Words are drawn on the picture only when the movie is not in English, or when a track is just the translated lines."
        }
        return "One file per movie lands in a Processed folder next to the folder you drop. The picture and original audio stay, and a louder stereo track is added."
    }

    func ffmpegURL() -> URL? {
        let bundled = Bundle.main.resourceURL?.appendingPathComponent("bin/ffmpeg")
        if let bundled, FileManager.default.isExecutableFile(atPath: bundled.path) {
            return bundled
        }
        return nil
    }

    func pythonURL() -> URL {
        let bundled = Bundle.main.resourceURL?.appendingPathComponent("python/bin/python3")
        if let bundled, FileManager.default.isExecutableFile(atPath: bundled.path) {
            return bundled
        }
        for path in ["/usr/local/bin/python3", "/opt/homebrew/bin/python3", "/usr/bin/python3"]
        where FileManager.default.isExecutableFile(atPath: path) {
            return URL(fileURLWithPath: path)
        }
        return URL(fileURLWithPath: "/usr/bin/python3")
    }

    func engineURL() -> URL {
        let sibling = Bundle.main.bundleURL
            .deletingLastPathComponent()
            .appendingPathComponent("engine.py")
        if FileManager.default.isReadableFile(atPath: sibling.path) {
            return sibling
        }
        return Bundle.main.url(forResource: "engine", withExtension: "py")!
    }
}

let appDelegate = AppDelegate()
let application = NSApplication.shared
application.delegate = appDelegate
application.setActivationPolicy(.regular)
application.run()

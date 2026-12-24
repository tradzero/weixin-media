// A short-lived macOS helper. No network access or user-provided message text.
import AppKit
import UserNotifications

let args = Array(CommandLine.arguments.dropFirst())
let event = args.first ?? "status"
let next = args.dropFirst().first ?? "retry"
let center = UNUserNotificationCenter.current()

func finish(_ result: String, _ code: Int32 = 0) -> Never {
    print(result)
    fflush(stdout)
    exit(code)
}

func post() {
    let content = UNMutableNotificationContent()
    let test = event == "test"
    if test {
        content.title = "通知测试 · 微信媒体助手"
        content.body = "若微信拒收回复，Mac 会在这里提醒你。此测试不会发送微信消息。"
    } else {
        content.title = event == "budget" ? "已暂停发送，避免超出回复上限" : "微信拒收回复，可能已达本轮上限"
        let recovery = [
            "next": "请在 ClawBot 回复「继续」，从上次确认的位置接着收。",
            "live": "请在 ClawBot 回复「实况」，接着收动态视频。",
            "zip": "请在 ClawBot 重新发送「打包」。",
            "audio": "请在 ClawBot 重新发送「音频」。",
            "retry": "请在 ClawBot 重新发送刚才的指令。"
        ]
        content.body = recovery[next] ?? recovery["retry"]!
    }
    let identifier = test ? "weixin-media-test" : "weixin-media-delivery"
    let request = UNNotificationRequest(identifier: identifier, content: content, trigger: nil)
    center.add(request) { error in
        if error != nil { finish("submit-error", 3) }
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.3) {
            center.getDeliveredNotifications { notices in
                let visible = notices.contains {
                    $0.request.identifier == identifier && abs($0.date.timeIntervalSinceNow) < 10
                }
                finish(visible ? "delivered" : "submitted")
            }
        }
    }
}

final class Delegate: NSObject, NSApplicationDelegate, UNUserNotificationCenterDelegate {
    func applicationDidFinishLaunching(_ notification: Notification) {
        guard ["status", "test", "refused", "budget"].contains(event) else { finish("invalid", 2) }
        center.getNotificationSettings { settings in
            if event == "status" {
                let auth = settings.authorizationStatus
                let status = auth == .authorized ? "authorized" : auth == .notDetermined ? "pending" : "off"
                finish("\(status) banners=\(settings.alertStyle != .none) center=\(settings.notificationCenterSetting == .enabled)")
            }
            if settings.authorizationStatus == .authorized {
                post()
            } else if settings.authorizationStatus == .notDetermined && event == "test" {
                center.requestAuthorization(options: [.alert]) { granted, error in
                    if granted { post() }
                    else { finish(error == nil ? "denied" : "request-error", 4) }
                }
            } else { finish("notifications-off", 4) }
        }
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification,
                                withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void) {
        completionHandler([.banner, .list])
    }
}

let app = NSApplication.shared
let delegate = Delegate()
app.setActivationPolicy(.accessory)
app.delegate = delegate
center.delegate = delegate
DispatchQueue.main.asyncAfter(deadline: .now() + (event == "test" ? 150.0 : 9.0)) {
    finish("timeout", 5)
}
app.run()

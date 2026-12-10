import Foundation
#if canImport(LuokeWindow)
import LuokeWindow
#endif

/// 本体自己画的字（菜单栏、设置里本体给的几行）也跟界面语言走：查主窗口（LuokeWindow）的英文表，规矩和主窗口的 `T()` 一样——
/// 中文原文就是键，带插值的照写 `LT("还有 \(n) 件")`，查表时插值换成 `%@`（键是「还有 %@ 件」）。
/// 没带主窗口编出来的本体没有英文表，照中文显示（`%@` 依次填回插值）。
struct LTText: ExpressibleByStringInterpolation {
    var key: String
    var args: [String]

    init(stringLiteral value: String) { key = value; args = [] }

    init(stringInterpolation: Interpolation) { key = stringInterpolation.key; args = stringInterpolation.args }

    struct Interpolation: StringInterpolationProtocol {
        var key = ""
        var args: [String] = []
        init(literalCapacity: Int, interpolationCount: Int) {}
        mutating func appendLiteral(_ literal: String) { key += literal }
        mutating func appendInterpolation<V>(_ value: V) { key += "%@"; args.append(String(describing: value)) }
    }

    /// 中文原文：`%@` 依次换回插值
    var chinese: String {
        guard !args.isEmpty else { return key }
        let parts = key.components(separatedBy: "%@")
        var out = parts[0]
        for (i, p) in parts.dropFirst().enumerated() { out += (i < args.count ? args[i] : "") + p }
        return out
    }
}

/// 现在是英文界面（日期这类不能查表的，照它换写法）；没带主窗口的本体只有中文
var ltEnglish: Bool {
    #if canImport(LuokeWindow)
    return L10n.current == .en
    #else
    return false
    #endif
}

/// 清单、主控给的中文（应用名、权限名、出错的原因）：表里有就译，没有照原样
func LTData(_ text: String) -> String { LT(LTText(stringLiteral: text)) }

/// 界面上的字：中文原文进，当前语言的字出
func LT(_ text: LTText) -> String {
    #if canImport(LuokeWindow)
    var t = LKText(stringLiteral: text.key)
    t.args = text.args
    return T(t)
    #else
    return text.chinese
    #endif
}

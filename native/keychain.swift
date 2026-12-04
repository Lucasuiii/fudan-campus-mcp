import Foundation
import Security

let identity: [String: Any] = [
    kSecClass as String: kSecClassGenericPassword,
    kSecAttrService as String: "personal.fudan-course-mcp.uis",
    kSecAttrAccount as String: "configured-login",
    kSecAttrSynchronizable as String: false
]

guard CommandLine.arguments.count == 2 else { exit(64) }

func fail(_ status: OSStatus) -> Never {
    exit(status == errSecItemNotFound ? 44 : 1)
}

switch CommandLine.arguments[1] {
case "store":
    let payload = FileHandle.standardInput.readDataToEndOfFile()
    guard !payload.isEmpty, payload.count <= 4096 else { exit(64) }
    let attributes = [kSecValueData as String: payload]
    var status = SecItemUpdate(identity as CFDictionary, attributes as CFDictionary)
    if status == errSecItemNotFound {
        status = SecItemAdd(identity.merging(attributes) { _, new in new } as CFDictionary, nil)
    }
    guard status == errSecSuccess else { fail(status) }
case "read":
    var query = identity
    query[kSecReturnData as String] = true
    query[kSecMatchLimit as String] = kSecMatchLimitOne
    var result: CFTypeRef?
    let status = SecItemCopyMatching(query as CFDictionary, &result)
    guard status == errSecSuccess else { fail(status) }
    guard let payload = result as? Data else { exit(1) }
    FileHandle.standardOutput.write(payload)
case "remove":
    let status = SecItemDelete(identity as CFDictionary)
    guard status == errSecSuccess || status == errSecItemNotFound else { fail(status) }
default:
    exit(64)
}

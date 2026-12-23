import CryptoKit
import Foundation
import LocalAuthentication
import Security

// Only encrypted data leaves the device as a stored credential. The private
// key representation can be used solely by the Secure Enclave that issued it.
struct Credential: Codable {
    let privateKey: Data
    let peer: Data
    let sealed: Data
}

enum AuthError: Error { case unavailable, invalidRequest }

func wrappingKey(_ secret: SharedSecret, _ identity: Data) -> SymmetricKey {
    secret.hkdfDerivedSymmetricKey(using: SHA256.self, salt: identity,
                                   sharedInfo: Data("MD-Vault".utf8), outputByteCount: 32)
}

func run() throws -> Data {
    guard CommandLine.arguments.count == 3 else { throw AuthError.invalidRequest }
    let context = LAContext()
    context.localizedReason = "解锁 MD-Vault 密码库"
    guard SecureEnclave.isAvailable,
          context.canEvaluatePolicy(.deviceOwnerAuthentication, error: nil)
    else { throw AuthError.unavailable }
    let identity = Data(CommandLine.arguments[2].utf8)
    let input = FileHandle.standardInput.readDataToEndOfFile()
    switch CommandLine.arguments[1] {
    case "protect":
        guard input.count == 32, let acl = SecAccessControlCreateWithFlags(
            nil, kSecAttrAccessibleWhenUnlockedThisDeviceOnly,
            [.privateKeyUsage, .userPresence], nil
        ) else { throw AuthError.unavailable }
        let key = try SecureEnclave.P256.KeyAgreement.PrivateKey(
            accessControl: acl, authenticationContext: context)
        let peer = P256.KeyAgreement.PrivateKey()
        let secret = try peer.sharedSecretFromKeyAgreement(with: key.publicKey)
        let box = try AES.GCM.seal(input, using: wrappingKey(secret, identity))
        guard let combined = box.combined else { throw AuthError.invalidRequest }
        return try JSONEncoder().encode(Credential(privateKey: key.dataRepresentation,
            peer: peer.publicKey.x963Representation, sealed: combined))
    case "recover":
        let item = try JSONDecoder().decode(Credential.self, from: input)
        let key = try SecureEnclave.P256.KeyAgreement.PrivateKey(
            dataRepresentation: item.privateKey, authenticationContext: context)
        let peer = try P256.KeyAgreement.PublicKey(x963Representation: item.peer)
        let secret = try key.sharedSecretFromKeyAgreement(with: peer)
        return try AES.GCM.open(AES.GCM.SealedBox(combined: item.sealed),
                                using: wrappingKey(secret, identity))
    default:
        throw AuthError.invalidRequest
    }
}

do {
    FileHandle.standardOutput.write(try run())
} catch {
    exit(error is AuthError ? 2 : 1)
}

package ru.pack.panel

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec
import org.json.JSONObject

/** Tokens, pending commands and print receipts stay private, encrypted and out of backups. */
class Vault(context: Context) {
    private val prefs = context.getSharedPreferences("pack_private", Context.MODE_PRIVATE)
    private val alias = "pack.warehouse.v1"

    private fun key(): SecretKey {
        val store = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        if (store.containsAlias(alias)) return store.getKey(alias, null) as SecretKey
        return KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
            .apply {
                init(
                    KeyGenParameterSpec.Builder(
                            alias,
                            KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT,
                        )
                        .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                        .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                        .build()
                )
            }
            .generateKey()
    }

    @Synchronized
    fun get(name: String): JSONObject? {
        val raw = prefs.getString(name, null) ?: return null
        return try {
            val all = Base64.decode(raw, Base64.NO_WRAP)
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, all.copyOfRange(0, 12)))
            cipher.updateAAD(name.toByteArray())
            JSONObject(String(cipher.doFinal(all.copyOfRange(12, all.size)), Charsets.UTF_8))
        } catch (_: Exception) {
            null
        }
    }

    @Synchronized
    fun put(name: String, value: JSONObject?) {
        if (value == null) {
            check(prefs.edit().remove(name).commit()) { "Не удалось сохранить состояние" }
            return
        }
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, key())
        cipher.updateAAD(name.toByteArray())
        val bytes = cipher.iv + cipher.doFinal(value.toString().toByteArray(Charsets.UTF_8))
        check(prefs.edit().putString(name, Base64.encodeToString(bytes, Base64.NO_WRAP)).commit()) {
            "Не удалось сохранить защиту от повторов"
        }
    }

    @Synchronized
    fun update(name: String, change: (JSONObject?) -> JSONObject?) {
        put(name, change(get(name)))
    }

    fun scope(server: String, user: String): String {
        val bytes =
            java.security.MessageDigest.getInstance("SHA-256").digest("$server|$user".toByteArray())
        return bytes.joinToString("") { "%02x".format(it) }
    }
}

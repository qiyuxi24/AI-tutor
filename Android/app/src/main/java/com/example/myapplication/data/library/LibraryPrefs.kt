package com.example.myapplication.data.library

import android.content.Context
import android.content.SharedPreferences

/**
 * 按账号持久化当前激活知识库 ID（非敏感 UI 偏好，用于冷启动与切库恢复）。
 *
 * 抽成接口便于 JVM 单测注入内存假实现，同时保证多账号切换互不串扰。
 */
interface LibraryPrefs {
    fun getActiveLibraryId(userName: String): String?
    fun setActiveLibraryId(userName: String, libraryId: String?)
}

class InMemoryLibraryPrefs : LibraryPrefs {
    private val map = mutableMapOf<String, String>()

    override fun getActiveLibraryId(userName: String): String? =
        if (userName.isBlank()) null else map[userName]

    override fun setActiveLibraryId(userName: String, libraryId: String?) {
        if (userName.isBlank()) return
        if (libraryId.isNullOrBlank()) map.remove(userName) else map[userName] = libraryId
    }
}

class SharedPreferencesLibraryPrefs(context: Context) : LibraryPrefs {
    private val prefs: SharedPreferences =
        context.applicationContext.getSharedPreferences(PREF_NAME, Context.MODE_PRIVATE)

    override fun getActiveLibraryId(userName: String): String? {
        if (userName.isBlank()) return null
        return prefs.getString(keyOf(userName), null)?.takeIf { it.isNotBlank() }
    }

    override fun setActiveLibraryId(userName: String, libraryId: String?) {
        if (userName.isBlank()) return
        val editor = prefs.edit()
        if (libraryId.isNullOrBlank()) {
            editor.remove(keyOf(userName))
        } else {
            editor.putString(keyOf(userName), libraryId)
        }
        editor.apply()
    }

    private fun keyOf(userName: String) = "active_lib_$userName"

    private companion object {
        const val PREF_NAME = "ai_tutor_library_prefs"
    }
}

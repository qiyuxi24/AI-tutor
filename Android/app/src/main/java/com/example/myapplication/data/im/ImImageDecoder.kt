package com.example.myapplication.data.im

import android.content.ContentValues
import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.os.Build
import android.os.Environment
import android.provider.MediaStore
import com.example.myapplication.data.remote.ApiError
import com.example.myapplication.data.remote.ApiResult
import com.example.myapplication.data.remote.ImApi
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.io.File
import java.io.FileOutputStream
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.TimeZone

/**
 * 线程安全的字节配额 LRU 缓存（默认 16 MB），同时兼容 Android 真机与纯 JVM 单测。
 */
class ImByteLruCache(
    private val maxBytes: Long = DEFAULT_MAX_BYTES,
) {
    private val map = LinkedHashMap<String, ByteArray>(32, 0.75f, true)
    private var currentBytes: Long = 0L

    @Synchronized
    fun get(key: String): ByteArray? = map[key]

    @Synchronized
    fun put(key: String, value: ByteArray) {
        val itemSize = value.size.toLong()
        if (itemSize <= 0L || itemSize > maxBytes) return
        map.remove(key)?.let { old -> currentBytes -= old.size.toLong() }
        map[key] = value
        currentBytes += itemSize
        trimToSize()
    }

    @Synchronized
    fun remove(key: String) {
        map.remove(key)?.let { old -> currentBytes -= old.size.toLong() }
    }

    @Synchronized
    fun evictAll() {
        map.clear()
        currentBytes = 0L
    }

    @Synchronized
    fun sizeBytes(): Long = currentBytes

    private fun trimToSize() {
        val it = map.entries.iterator()
        while (currentBytes > maxBytes && it.hasNext()) {
            val eldest = it.next()
            currentBytes -= eldest.value.size.toLong()
            it.remove()
        }
    }

    companion object {
        const val DEFAULT_MAX_BYTES: Long = 16L * 1024 * 1024
    }
}

/**
 * 2-pass `BitmapFactory` 防 OOM 解码器（≤2048px 长边 + 25MP 解压炸弹门禁）。
 */
object ImImageDecoder {
    const val DEFAULT_MAX_EDGE_PX: Int = 2048
    const val MAX_IMAGE_PIXELS: Long = 25_000_000L

    /**
     * 计算 2 的幂次降采样率；宽/高非法或总像素超过 25MP 返回 `null`。
     */
    fun computeInSampleSizeOrNull(
        width: Int,
        height: Int,
        maxEdgePx: Int = DEFAULT_MAX_EDGE_PX,
        maxPixels: Long = MAX_IMAGE_PIXELS,
    ): Int? {
        if (width <= 0 || height <= 0 || maxEdgePx <= 0) return null
        val totalPixels = width.toLong() * height.toLong()
        if (totalPixels <= 0L || totalPixels > maxPixels) return null
        var sample = 1
        while ((width / sample) > maxEdgePx || (height / sample) > maxEdgePx) {
            sample *= 2
        }
        return sample
    }

    fun computeInSampleSize(
        width: Int,
        height: Int,
        maxEdgePx: Int = DEFAULT_MAX_EDGE_PX,
    ): Int = computeInSampleSizeOrNull(width, height, maxEdgePx) ?: 1

    /**
     * 2-pass `BitmapFactory` 解码：先 `inJustDecodeBounds = true` 探测真实宽高与像素上限，
     * 再按 `inSampleSize` 降采样解码，彻底杜绝超高分辨率图片 OOM。
     */
    fun decodeSampledBitmap(
        bytes: ByteArray,
        maxEdgePx: Int = DEFAULT_MAX_EDGE_PX,
    ): Bitmap? {
        if (bytes.isEmpty()) return null
        val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        BitmapFactory.decodeByteArray(bytes, 0, bytes.size, bounds)
        val sample = computeInSampleSizeOrNull(
            width = bounds.outWidth,
            height = bounds.outHeight,
            maxEdgePx = maxEdgePx,
        ) ?: return null

        val decodeOpts = BitmapFactory.Options().apply {
            inSampleSize = sample
            inJustDecodeBounds = false
            inPreferredConfig = Bitmap.Config.ARGB_8888
        }
        return runCatching {
            BitmapFactory.decodeByteArray(bytes, 0, bytes.size, decodeOpts)
        }.getOrNull()
    }
}

/**
 * 安全附件下载落盘（API 29+ 写入 `MediaStore.Downloads/AITutor`，API 24–28 写入应用专属 `Downloads` 目录），
 * 全程 64 KB 流式拷贝，绝不触发 `FileUriExposedException` 或申请废弃的存储权限。
 */
object ImAttachmentDownloader {

    data class SavedFileResult(
        val filename: String,
        val displayLocation: String,
        val bytesWritten: Long,
    )

    suspend fun downloadToDevice(
        context: Context,
        imApi: ImApi,
        attachmentId: String,
        rawFilename: String,
        mimeType: String,
    ): ApiResult<SavedFileResult> = withContext(Dispatchers.IO) {
        val safeName = sanitizeFilename(rawFilename)
        val safeMime = mimeType.ifBlank { "application/octet-stream" }

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            val resolver = context.contentResolver
            val values = ContentValues().apply {
                put(MediaStore.Downloads.DISPLAY_NAME, safeName)
                put(MediaStore.Downloads.MIME_TYPE, safeMime)
                put(
                    MediaStore.Downloads.RELATIVE_PATH,
                    "${Environment.DIRECTORY_DOWNLOADS}/AITutor",
                )
                put(MediaStore.Downloads.IS_PENDING, 1)
            }
            val uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)
                ?: return@withContext ApiResult.Failure(
                    ApiError(ApiError.LOCAL_HTTP, "无法创建系统下载文件"),
                )

            val result = try {
                val out = resolver.openOutputStream(uri)
                if (out == null) {
                    runCatching { resolver.delete(uri, null, null) }
                    return@withContext ApiResult.Failure(
                        ApiError(ApiError.LOCAL_HTTP, "无法打开下载输出流"),
                    )
                }
                out.use { stream ->
                    imApi.downloadFileToOutput(attachmentId, stream)
                }
            } catch (e: CancellationException) {
                runCatching { resolver.delete(uri, null, null) }
                throw e
            } catch (e: Exception) {
                runCatching { resolver.delete(uri, null, null) }
                return@withContext ApiResult.Failure(
                    ApiError(ApiError.LOCAL_NETWORK, "保存文件失败：${e.message ?: "未知错误"}"),
                )
            }

            when (result) {
                is ApiResult.Success -> {
                    val done = ContentValues().apply {
                        put(MediaStore.Downloads.IS_PENDING, 0)
                    }
                    runCatching { resolver.update(uri, done, null, null) }
                    ApiResult.Success(
                        SavedFileResult(
                            filename = safeName,
                            displayLocation = "系统下载目录/AITutor/$safeName",
                            bytesWritten = result.value,
                        ),
                    )
                }

                is ApiResult.Failure -> {
                    runCatching { resolver.delete(uri, null, null) }
                    result
                }
            }
        } else {
            val baseDir = context.getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS)
                ?: File(context.filesDir, "downloads")
            if (!baseDir.exists()) {
                baseDir.mkdirs()
            }
            val target = uniqueFile(baseDir, safeName)
            val result = try {
                FileOutputStream(target).use { out ->
                    imApi.downloadFileToOutput(attachmentId, out)
                }
            } catch (e: CancellationException) {
                runCatching { if (target.exists()) target.delete() }
                throw e
            } catch (e: Exception) {
                runCatching { if (target.exists()) target.delete() }
                return@withContext ApiResult.Failure(
                    ApiError(ApiError.LOCAL_NETWORK, "保存文件失败：${e.message ?: "未知错误"}"),
                )
            }

            when (result) {
                is ApiResult.Success -> ApiResult.Success(
                    SavedFileResult(
                        filename = target.name,
                        displayLocation = "应用下载目录/${target.name}",
                        bytesWritten = result.value,
                    ),
                )

                is ApiResult.Failure -> {
                    runCatching { if (target.exists()) target.delete() }
                    result
                }
            }
        }
    }

    private val STRIP_UNSAFE_FILENAME_CHARS = Regex(
        """[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]""",
    )
    private const val MAX_LOCAL_FILENAME_LEN = 100

    internal fun sanitizeFilename(raw: String): String {
        val base = raw.substringAfterLast('/').substringAfterLast('\\')
            .replace(STRIP_UNSAFE_FILENAME_CHARS, "")
            .trim()
        if (base.isBlank() || base == "." || base == "..") return "attachment.bin"
        if (base.length <= MAX_LOCAL_FILENAME_LEN) return base

        val dot = base.lastIndexOf('.')
        if (dot > 0 && dot < base.length - 1) {
            val ext = base.substring(dot)
            if (ext.length < MAX_LOCAL_FILENAME_LEN) {
                val keep = MAX_LOCAL_FILENAME_LEN - ext.length
                val stem = base.substring(0, dot).take(keep).trimEnd(' ', '.')
                return "${stem.ifEmpty { "file" }}$ext"
            }
        }
        return base.take(MAX_LOCAL_FILENAME_LEN)
    }

    private fun uniqueFile(dir: File, filename: String): File {
        var candidate = File(dir, filename)
        if (!candidate.exists()) return candidate
        val dot = filename.lastIndexOf('.')
        val stem = if (dot > 0) filename.substring(0, dot) else filename
        val ext = if (dot > 0) filename.substring(dot) else ""
        var idx = 1
        while (candidate.exists() && idx < 1000) {
            candidate = File(dir, "${stem}_$idx$ext")
            idx++
        }
        return candidate
    }
}

/**
 * ISO-8601 UTC 时间解析、友好时间展示与 120s 撤回窗口判定（兼容 API 24+ 与纯 JVM）。
 */
object ImTimeHelper {
    private const val RECALL_WINDOW_MS = 120_000L
    private val ISO_REGEX = Regex(
        """^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?(?:Z|\+00:00)?$""",
    )

    fun parseUtcIsoToMs(iso: String?): Long? {
        val text = iso?.trim()?.takeIf { it.isNotEmpty() } ?: return null
        val match = ISO_REGEX.matchEntire(text) ?: return null
        val basePart = match.groupValues[1]
        val fracPart = match.groupValues[2]
        val msPart = when {
            fracPart.isEmpty() -> "000"
            fracPart.length >= 3 -> fracPart.substring(0, 3)
            else -> fracPart.padEnd(3, '0')
        }
        return runCatching {
            val sdf = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss.SSS", Locale.US).apply {
                timeZone = TimeZone.getTimeZone("UTC")
                isLenient = false
            }
            sdf.parse("$basePart.$msPart")?.time
        }.getOrNull()
    }

    fun isWithinRecallWindow(createdAtIso: String?, nowMs: Long = System.currentTimeMillis()): Boolean {
        val createdMs = parseUtcIsoToMs(createdAtIso) ?: return true
        return (nowMs - createdMs) <= RECALL_WINDOW_MS
    }

    fun formatShortTime(iso: String?, nowMs: Long = System.currentTimeMillis()): String {
        val ms = parseUtcIsoToMs(iso) ?: return ""
        val date = Date(ms)
        val now = Date(nowMs)
        val dayFmt = SimpleDateFormat("yyyyMMdd", Locale.getDefault())
        val sameDay = dayFmt.format(date) == dayFmt.format(now)
        val pattern = if (sameDay) "HH:mm" else "M月d日 HH:mm"
        return SimpleDateFormat(pattern, Locale.getDefault()).format(date)
    }

    fun formatFileSize(bytes: Long): String = when {
        bytes < 1024L -> "${bytes.coerceAtLeast(0L)} B"
        bytes < 1024L * 1024L -> String.format(Locale.US, "%.1f KB", bytes / 1024.0)
        else -> String.format(Locale.US, "%.1f MB", bytes / (1024.0 * 1024.0))
    }
}

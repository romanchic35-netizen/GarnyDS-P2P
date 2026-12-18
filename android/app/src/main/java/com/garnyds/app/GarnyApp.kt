package com.garnyds.app

import android.app.Application
import android.util.Log
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import java.io.File

/**
 * Точка входа приложения: один раз запускает Python и локальный сервер GarnyDS.
 *
 * Сервер живёт в фоновом потоке процесса, поэтому при повороте экрана и
 * пересоздании Activity ничего не перезапускается. Порт забирает MainActivity
 * (ждёт [serverPort]) и открывает по нему WebView.
 */
class GarnyApp : Application() {

    override fun onCreate() {
        super.onCreate()
        // Python стартует в фоне: инициализация Chaquopy занимает секунды и не
        // должна блокировать появление окна с индикатором загрузки.
        Thread({ bootPython() }, "garnyds-python").apply {
            isDaemon = true
            start()
        }
    }

    private fun bootPython() {
        try {
            if (!Python.isStarted()) {
                Python.start(AndroidPlatform(this))
            }
            val module = Python.getInstance().getModule("garnyds_android")
            val staticDir = extractStatic()
            val started = module.callAttr(
                "start",
                filesDir.absolutePath,
                staticDir.absolutePath,
                PREFERRED_PORT
            ).toInt()
            if (started <= 0) {
                lastError = module.callAttr("last_error").toString()
                Log.e(TAG, "сервер не запустился: $lastError")
                return
            }
            serverPort = started
            Log.i(TAG, "сервер GarnyDS слушает порт $started")
        } catch (error: Throwable) {
            lastError = error.message ?: error.toString()
            Log.e(TAG, "Python не запустился", error)
        }
    }

    /**
     * Распаковывает assets/static во внутреннюю память: Starlette отдаёт файлы
     * интерфейса с диска (`FileResponse`), а из APK их читать нельзя.
     * Повторно копирует при смене версии или после переустановки приложения:
     * даже с тем же номером версии меняется время обновления пакета, иначе
     * пересобранный APK оставил бы на телефоне старый интерфейс.
     */
    @Suppress("DEPRECATION")
    private fun extractStatic(): File {
        val target = File(filesDir, "static")
        val stamp = File(target, ".version")
        val version = try {
            val info = packageManager.getPackageInfo(packageName, 0)
            "${info.versionName ?: ""}@${info.lastUpdateTime}"
        } catch (error: Exception) {
            ""
        }
        if (stamp.isFile && version.isNotEmpty() && stamp.readText().trim() == version) {
            return target
        }
        target.listFiles()?.forEach { item -> item.deleteRecursively() }
        target.mkdirs()
        copyAsset("static", target)
        stamp.writeText(version)
        Log.i(TAG, "интерфейс распакован в ${target.absolutePath}")
        return target
    }

    private fun copyAsset(assetPath: String, target: File) {
        val children = assets.list(assetPath) ?: emptyArray()
        if (children.isEmpty()) {
            target.parentFile?.mkdirs()
            assets.open(assetPath).use { input ->
                target.outputStream().use { output -> input.copyTo(output) }
            }
            return
        }
        target.mkdirs()
        for (child in children) {
            copyAsset("$assetPath/$child", File(target, child))
        }
    }

    companion object {
        private const val TAG = "GarnyDS"
        private const val PREFERRED_PORT = 8000

        /** Порт локального сервера; 0 — сервер ещё не поднялся. */
        @Volatile
        var serverPort: Int = 0
            private set

        /** Текст ошибки запуска Python/сервера (пустая строка — ошибок нет). */
        @Volatile
        var lastError: String = ""
            private set
    }
}

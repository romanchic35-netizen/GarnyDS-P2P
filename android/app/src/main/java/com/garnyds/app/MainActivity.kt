package com.garnyds.app

import android.Manifest
import android.app.Activity
import android.app.DownloadManager
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.net.http.SslError
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.util.Log
import android.view.Gravity
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.webkit.JavascriptInterface
import android.webkit.PermissionRequest
import android.webkit.SslErrorHandler
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.TextView

/**
 * Окно GarnyDS на смартфоне: WebView поверх встроенного локального сервера.
 *
 * Интерфейс открывается с параметром ``?shell=android`` — по нему app.js
 * включает мобильную раскладку и прячет недоступное на телефоне (виртуальная
 * LAN, демонстрация экрана, выбор диска).
 */
class MainActivity : Activity() {

    private lateinit var webView: WebView
    private lateinit var overlay: LinearLayout
    private lateinit var progress: ProgressBar
    private lateinit var status: TextView

    private var fileCallback: ValueCallback<Array<Uri>>? = null
    private var pageUrl: String = ""

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        buildUi()
        configureWebView()
        requestMediaPermissions()
        requestStoragePermission()
        waitForServer()
    }

    // --------------------------------- UI ---------------------------------- //

    private fun buildUi() {
        val density = resources.displayMetrics.density
        val padding = (28 * density).toInt()

        webView = WebView(this)
        webView.visibility = View.INVISIBLE
        webView.setBackgroundColor(getColor(R.color.garnyds_bg))

        progress = ProgressBar(this)
        status = TextView(this).apply {
            text = getString(R.string.loading)
            textSize = 18f
            gravity = Gravity.CENTER
            setTextColor(getColor(R.color.garnyds_text))
        }
        val hint = TextView(this).apply {
            text = getString(R.string.loading_hint)
            textSize = 14f
            gravity = Gravity.CENTER
            setTextColor(getColor(R.color.garnyds_text))
            alpha = 0.7f
        }

        overlay = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER
            setPadding(padding, padding, padding, padding)
            addView(progress, LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT))
            addView(status, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))
            addView(hint, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))
        }

        val root = FrameLayout(this)
        root.setBackgroundColor(getColor(R.color.garnyds_bg))
        root.addView(webView, FrameLayout.LayoutParams(MATCH_PARENT, MATCH_PARENT))
        root.addView(
            overlay,
            FrameLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT, Gravity.CENTER)
        )
        setContentView(root)
    }

    private fun configureWebView() {
        val settings = webView.settings
        settings.javaScriptEnabled = true
        settings.domStorageEnabled = true
        settings.databaseEnabled = true
        // Звук/видео в комнате стартуют по действию пользователя, но подсказку
        // «нажмите, чтобы включить» WebView иногда показывает и после него.
        settings.mediaPlaybackRequiresUserGesture = false
        settings.cacheMode = WebSettings.LOAD_DEFAULT
        settings.allowFileAccess = false
        settings.allowContentAccess = false
        settings.setSupportMultipleWindows(false)
        settings.useWideViewPort = true
        settings.mixedContentMode = WebSettings.MIXED_CONTENT_COMPATIBILITY_MODE

        // Мост сохранения файлов: WebView не умеет скачивать сам (blob-ссылки и
        // <a download> в нём не работают), поэтому файл забирает DownloadManager.
        webView.addJavascriptInterface(ShellBridge(), "GarnyShell")

        webView.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(
                view: WebView?,
                request: WebResourceRequest?
            ): Boolean {
                val target = request?.url ?: return false
                return openExternally(target)
            }

            // Сертификат GarnyDS самоподписанный: на компьютере окно WebView2
            // принимает его (IGNORE_SSL_ERRORS в app/main.py). WebView телефона
            // по умолчанию запрос отменяет, и wss:// к комнате на ПК, а также
            // запросы к https://<IP ПК> не проходят — гость «не подключается».
            override fun onReceivedSslError(
                view: WebView?,
                handler: SslErrorHandler?,
                error: SslError?
            ) {
                Log.w(TAG, "самоподписанный сертификат комнаты принят: ${error?.primaryError}")
                handler?.proceed()
            }

            override fun onPageFinished(view: WebView?, url: String?) {
                super.onPageFinished(view, url)
                overlay.visibility = View.GONE
                webView.visibility = View.VISIBLE
            }
        }

        webView.webChromeClient = object : WebChromeClient() {
            override fun onPermissionRequest(request: PermissionRequest?) {
                if (request == null) {
                    return
                }
                val granted = request.resources.filter { resource ->
                    resource == PermissionRequest.RESOURCE_AUDIO_CAPTURE ||
                        resource == PermissionRequest.RESOURCE_VIDEO_CAPTURE
                }
                if (granted.isEmpty()) {
                    request.deny()
                    return
                }
                // Разрешения телефона уже запрошены в requestMediaPermissions();
                // здесь остаётся выдать их странице.
                try {
                    request.grant(granted.toTypedArray())
                } catch (error: Exception) {
                    Log.w(TAG, "камера/микрофон недоступны для страницы", error)
                    request.deny()
                }
            }

            override fun onShowFileChooser(
                view: WebView?,
                callback: ValueCallback<Array<Uri>>?,
                params: FileChooserParams?
            ): Boolean {
                fileCallback?.onReceiveValue(null)
                fileCallback = callback
                val multiple = params?.mode == FileChooserParams.MODE_OPEN_MULTIPLE
                val type = params?.acceptTypes?.firstOrNull { it.isNotBlank() } ?: "*/*"
                val intent = Intent(Intent.ACTION_GET_CONTENT).apply {
                    addCategory(Intent.CATEGORY_OPENABLE)
                    this.type = type
                    putExtra(Intent.EXTRA_ALLOW_MULTIPLE, multiple)
                }
                return try {
                    startActivityForResult(
                        Intent.createChooser(intent, getString(R.string.pick_file)),
                        PICK_FILE_REQUEST
                    )
                    true
                } catch (error: Exception) {
                    Log.w(TAG, "нет приложения для выбора файла", error)
                    fileCallback = null
                    false
                }
            }
        }

        // Ссылки на файлы комнаты отдаём менеджеру загрузок, остальные —
        // системному обработчику: раньше локальные адреса отбрасывались и
        // скачивание на телефоне просто не начиналось.
        webView.setDownloadListener { url, _, contentDisposition, mimeType, _ ->
            val target = try {
                Uri.parse(url)
            } catch (error: Exception) {
                Log.w(TAG, "некорректная ссылка загрузки: $url", error)
                null
            }
            if (target != null &&
                enqueueLocalDownload(
                    target,
                    suggestFileName(target, contentDisposition),
                    mimeType
                )
            ) {
                return@setDownloadListener
            }
            openExternally(Uri.parse(url))
        }
    }

    /** Внешняя ссылка уходит в браузер; адреса локального сервера — в WebView. */
    private fun openExternally(target: Uri): Boolean {
        val host = target.host ?: return false
        if (host == "127.0.0.1" || host == "localhost" || host == "::1") {
            return false
        }
        val scheme = target.scheme ?: ""
        if (scheme != "http" && scheme != "https") {
            return false
        }
        return try {
            startActivity(Intent(Intent.ACTION_VIEW, target))
            true
        } catch (error: Exception) {
            Log.w(TAG, "не удалось открыть ссылку $target", error)
            false
        }
    }

    // ------------------------------ Сервер -------------------------------- //

    /** Ждёт готовности Python-сервера и открывает интерфейс. */
    private fun waitForServer() {
        val thread = Thread {
            val deadline = System.currentTimeMillis() + SERVER_WAIT_MS
            while (System.currentTimeMillis() < deadline) {
                val port = GarnyApp.serverPort
                if (port > 0) {
                    showUi(port)
                    return@Thread
                }
                val failure = GarnyApp.lastError
                if (failure.isNotEmpty()) {
                    showError(failure)
                    return@Thread
                }
                try {
                    Thread.sleep(200)
                } catch (interrupted: InterruptedException) {
                    return@Thread
                }
            }
            showError(getString(R.string.error_timeout))
        }
        thread.isDaemon = true
        thread.name = "garnyds-wait"
        thread.start()
    }

    private fun showUi(port: Int) {
        runOnUiThread {
            if (isFinishing || isDestroyed) {
                return@runOnUiThread
            }
            pageUrl = "http://127.0.0.1:$port/?shell=android"
            Log.i(TAG, "открываю $pageUrl")
            webView.loadUrl(pageUrl)
        }
    }

    private fun showError(message: String) {
        runOnUiThread {
            if (isFinishing || isDestroyed) {
                return@runOnUiThread
            }
            progress.visibility = View.GONE
            status.text = getString(R.string.error_title) + "\n\n" + message
            overlay.visibility = View.VISIBLE
            webView.visibility = View.GONE
        }
    }

    // ------------------------- Сохранение файлов --------------------------- //

    /**
     * Ставит файл в системный менеджер загрузок (папка «Загрузки»).
     *
     * Принимаются только адреса локального сервера приложения: страница
     * объявляет файлы ссылками `/api/files/<id>/content`, поэтому чужие адреса
     * и `file://` сюда попасть не могут.
     */
    private fun enqueueLocalDownload(
        target: Uri,
        fileName: String,
        mimeType: String?
    ): Boolean {
        if (!isLocalFileUrl(target)) {
            return false
        }
        val safeName = safeFileName(fileName)
        return try {
            val request = DownloadManager.Request(target).apply {
                setTitle(safeName)
                setDescription(getString(R.string.save_file_hint))
                setNotificationVisibility(
                    DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED
                )
                setDestinationInExternalPublicDir(
                    Environment.DIRECTORY_DOWNLOADS,
                    safeName
                )
                setAllowedOverMetered(true)
                setAllowedOverRoaming(true)
                val type = (mimeType ?: "").trim()
                if (type.isNotEmpty() && type != "application/octet-stream") {
                    setMimeType(type)
                }
            }
            val manager = getSystemService(DOWNLOAD_SERVICE) as? DownloadManager
            if (manager == null) {
                Log.w(TAG, "менеджер загрузок недоступен")
                return false
            }
            manager.enqueue(request)
            Log.i(TAG, "файл встал в очередь «Загрузок»: $safeName")
            true
        } catch (error: Exception) {
            Log.w(TAG, "не удалось поставить файл в загрузку: $target", error)
            false
        }
    }

    /** Ссылка ведёт на файл локального сервера приложения. */
    private fun isLocalFileUrl(target: Uri): Boolean {
        val scheme = (target.scheme ?: "").lowercase()
        if (scheme != "http" && scheme != "https") {
            return false
        }
        val host = (target.host ?: "").lowercase()
        if (host != "127.0.0.1" && host != "localhost" && host != "::1") {
            return false
        }
        return (target.path ?: "").startsWith("/api/files/")
    }

    /** Имя файла для «Загрузок»: без путей, кавычек и двоеточий. */
    private fun safeFileName(value: String?): String {
        val base = (value ?: "").trim().replace('\\', '/').substringAfterLast('/')
        val cleaned = base
            .replace(Regex("""[\\/:*?"<>|\u0000-\u001f]"""), "_")
            .trim()
            .trim('.')
        return if (cleaned.isEmpty()) "garnyds-file" else cleaned.take(120)
    }

    /** Имя файла из Content-Disposition, а если его нет — из адреса. */
    private fun suggestFileName(target: Uri, contentDisposition: String?): String {
        val disposition = (contentDisposition ?: "")
        val marker = "filename="
        val index = disposition.indexOf(marker, ignoreCase = true)
        if (index >= 0) {
            val raw = disposition.substring(index + marker.length)
                .substringBefore(';')
                .trim()
                .trim('"')
            if (raw.isNotEmpty()) {
                return raw
            }
        }
        val last = (target.lastPathSegment ?: "").trim()
        return if (last.isEmpty()) "garnyds-file" else last
    }

    /**
     * Мост для app.js: `GarnyShell.saveFile(url, name)`.
     *
     * Вызывается из JavaScript в фоновом потоке WebView и возвращает `true`,
     * если загрузка поставлена в очередь.
     */
    inner class ShellBridge {
        @JavascriptInterface
        fun saveFile(url: String?, name: String?): Boolean {
            val value = (url ?: "").trim()
            if (value.isEmpty()) {
                return false
            }
            val target = try {
                Uri.parse(value)
            } catch (error: Exception) {
                Log.w(TAG, "мост: некорректная ссылка $value", error)
                return false
            }
            val fileName = (name ?: "").trim()
                .ifEmpty { suggestFileName(target, null) }
            return enqueueLocalDownload(target, fileName, null)
        }
    }

    // ---------------------------- Разрешения ------------------------------ //

    private fun requestMediaPermissions() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.M) {
            return
        }
        val wanted = arrayOf(Manifest.permission.CAMERA, Manifest.permission.RECORD_AUDIO)
            .filter { checkSelfPermission(it) != PackageManager.PERMISSION_GRANTED }
        if (wanted.isNotEmpty()) {
            requestPermissions(wanted.toTypedArray(), MEDIA_PERMISSIONS_REQUEST)
        }
    }

    // Папке «Загрузки» до Android 10 (API 28) нужно явное разрешение на запись.
    // Начиная с API 29 DownloadManager пишет туда без него, поэтому в манифесте
    // разрешение объявлено с maxSdkVersion="28".
    private fun requestStoragePermission() {
        if (Build.VERSION.SDK_INT > Build.VERSION_CODES.P) {
            return
        }
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.M) {
            return
        }
        val granted = checkSelfPermission(Manifest.permission.WRITE_EXTERNAL_STORAGE) ==
            PackageManager.PERMISSION_GRANTED
        if (granted) {
            return
        }
        requestPermissions(
            arrayOf(Manifest.permission.WRITE_EXTERNAL_STORAGE),
            STORAGE_PERMISSIONS_REQUEST
        )
    }

    // ---------------------------- Результаты ------------------------------ //

    @Deprecated("Activity Result API требует androidx, оболочке хватает этого")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        if (requestCode != PICK_FILE_REQUEST) {
            super.onActivityResult(requestCode, resultCode, data)
            return
        }
        val callback = fileCallback
        fileCallback = null
        if (callback == null) {
            return
        }
        var picked: Array<Uri>? = null
        if (resultCode == RESULT_OK && data != null) {
            val clip = data.clipData
            picked = when {
                clip != null && clip.itemCount > 0 -> Array(clip.itemCount) { index ->
                    clip.getItemAt(index).uri
                }
                data.data != null -> arrayOf(data.data!!)
                else -> null
            }
        }
        callback.onReceiveValue(picked)
    }

    override fun onBackPressed() {
        if (::webView.isInitialized && webView.canGoBack()) {
            webView.goBack()
            return
        }
        super.onBackPressed()
    }

    override fun onDestroy() {
        if (::webView.isInitialized) {
            webView.stopLoading()
            webView.destroy()
        }
        super.onDestroy()
    }

    companion object {
        private const val TAG = "GarnyDS"
        private const val PICK_FILE_REQUEST = 401
        private const val MEDIA_PERMISSIONS_REQUEST = 402
        private const val STORAGE_PERMISSIONS_REQUEST = 403

        // Инициализация Python на слабом телефоне занимает до полуминуты.
        private const val SERVER_WAIT_MS = 60_000L
    }
}

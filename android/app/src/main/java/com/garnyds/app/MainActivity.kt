package com.garnyds.app

import android.Manifest
import android.app.Activity
import android.app.DownloadManager
import android.app.PictureInPictureParams
import android.content.Intent
import android.content.pm.ActivityInfo
import android.content.pm.PackageManager
import android.content.res.Configuration
import android.media.AudioDeviceCallback
import android.media.AudioDeviceInfo
import android.media.AudioManager
import android.net.Uri
import android.net.http.SslError
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.util.Log
import android.util.Rational
import android.view.Gravity
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.view.WindowInsets
import android.view.WindowInsetsController
import android.view.WindowManager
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
import java.util.concurrent.Executor

/**
 * Окно GarnyDS на смартфоне: WebView поверх встроенного локального сервера.
 *
 * Интерфейс открывается с параметром ``?shell=android`` — по нему app.js
 * включает мобильную раскладку и прячет недоступное на телефоне (виртуальная
 * LAN, демонстрация экрана, выбор диска).
 */
class MainActivity : Activity() {

    private lateinit var rootLayout: FrameLayout
    private lateinit var webView: WebView
    private lateinit var overlay: LinearLayout
    private lateinit var progress: ProgressBar
    private lateinit var status: TextView

    private var fileCallback: ValueCallback<Array<Uri>>? = null
    private var pageUrl: String = ""

    // Полноэкранное видео: WebView отдаёт <video> в onShowCustomView, и без
    // собственного слоя поверх интерфейса кнопка полного экрана не работает.
    private var customView: View? = null
    private var customViewCallback: WebChromeClient.CustomViewCallback? = null
    private var savedOrientation: Int = ActivityInfo.SCREEN_ORIENTATION_UNSPECIFIED

    // Звук звонка: разговорный режим и маршрутизация на гарнитуру/Bluetooth.
    private var callAudioActive = false
    private var routingInProgress = false
    // Куда пользователь хочет слышать звонок без гарнитуры: true — основной
    // динамик (громкая связь), false — разговорный динамик «у уха».
    @Volatile
    private var preferMainSpeaker = true
    // Когда последний раз поправляли маршрут: защита от дребезга слушателя.
    private var routeFixAt = 0L
    // Сколько поправок маршрута осталось на этот звонок: прошивка может
    // бесконечно возвращать разговорный динамик, и без лимита телефон
    // переключал бы звук каждые полсекунды весь звонок.
    private var routeFixBudget = ROUTE_FIX_MAX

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

        rootLayout = FrameLayout(this)
        rootLayout.setBackgroundColor(getColor(R.color.garnyds_bg))
        rootLayout.addView(webView, FrameLayout.LayoutParams(MATCH_PARENT, MATCH_PARENT))
        rootLayout.addView(
            overlay,
            FrameLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT, Gravity.CENTER)
        )
        setContentView(rootLayout)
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
                    return
                }
                // Микрофон выдан — включаем разговорную маршрутизацию звука,
                // чтобы звонок шёл в гарнитуру, а не в разговорный динамик.
                if (granted.contains(PermissionRequest.RESOURCE_AUDIO_CAPTURE)) {
                    runOnUiThread { beginCallAudio() }
                }
            }

            override fun onShowCustomView(
                view: View?,
                callback: WebChromeClient.CustomViewCallback?
            ) {
                if (view == null) {
                    callback?.onCustomViewHidden()
                    return
                }
                // Повторный запрос полного экрана: сначала убираем прошлый слой.
                if (customView != null) {
                    callback?.onCustomViewHidden()
                    return
                }
                customView = view
                customViewCallback = callback
                savedOrientation = requestedOrientation
                view.setBackgroundColor(getColor(R.color.garnyds_bg))
                rootLayout.addView(
                    view,
                    FrameLayout.LayoutParams(MATCH_PARENT, MATCH_PARENT, Gravity.CENTER)
                )
                webView.visibility = View.INVISIBLE
                overlay.visibility = View.GONE
                applyImmersiveFullscreen()
                try {
                    requestedOrientation = ActivityInfo.SCREEN_ORIENTATION_SENSOR_LANDSCAPE
                } catch (error: Exception) {
                    Log.w(TAG, "поворот для полного экрана недоступен", error)
                }
                window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
            }

            override fun onHideCustomView() {
                hideCustomViewNow()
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

    // --------------------------- Полный экран ------------------------------ //

    /** Скрывает системные панели, пока идёт полноэкранное видео. */
    @Suppress("DEPRECATION")
    private fun applyImmersiveFullscreen() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            window.setDecorFitsSystemWindows(false)
            val controller = window.insetsController
            if (controller != null) {
                controller.hide(WindowInsets.Type.systemBars())
                controller.systemBarsBehavior =
                    WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
            }
            return
        }
        window.decorView.systemUiVisibility = (
            View.SYSTEM_UI_FLAG_FULLSCREEN or
                View.SYSTEM_UI_FLAG_HIDE_NAVIGATION or
                View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN or
                View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION or
                View.SYSTEM_UI_FLAG_LAYOUT_STABLE or
                View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
            )
    }

    /** Возвращает системные панели после выхода из полного экрана. */
    @Suppress("DEPRECATION")
    private fun restoreSystemUi() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            window.setDecorFitsSystemWindows(true)
            window.insetsController?.show(WindowInsets.Type.systemBars())
            return
        }
        window.decorView.systemUiVisibility = View.SYSTEM_UI_FLAG_VISIBLE
    }

    /** Закрывает полноэкранное видео так же, как это делает WebView. */
    private fun hideCustomViewNow() {
        val callback = customViewCallback
        val view = customView
        if (view == null) {
            customViewCallback = null
            callback?.onCustomViewHidden()
            return
        }
        customView = null
        customViewCallback = null
        if (::rootLayout.isInitialized) {
            try {
                rootLayout.removeView(view)
            } catch (error: Exception) {
                Log.w(TAG, "слой полного экрана уже убран", error)
            }
        }
        restoreSystemUi()
        try {
            requestedOrientation = savedOrientation
        } catch (error: Exception) {
            Log.w(TAG, "поворот после полного экрана не вернулся", error)
        }
        window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        if (::webView.isInitialized) {
            webView.visibility = View.VISIBLE
        }
        callback?.onCustomViewHidden()
    }

    // ------------------------ Звук звонка и гарнитура ----------------------- //

    private val audioExecutor: Executor = Executor { command -> runOnUiThread(command) }

    // Отложенные повторы маршрутизации: движок WebView поднимает звук звонка
    // сам и с задержкой, поэтому одного раннего выбора устройства мало.
    private val routeHandler = Handler(Looper.getMainLooper())
    private val routeFixRunnable = Runnable {
        if (callAudioActive) {
            applyCallRouting()
        }
    }

    // Слушатель устройств срабатывает пачкой при любом изменении в системе:
    // поправку откладываем и ограничиваем частоту, иначе каждый чих (подключение
    // Bluetooth, смена громкости) заново дёргает аудио-маршрут.
    private val audioDeviceCallback = object : AudioDeviceCallback() {
        override fun onAudioDevicesAdded(addedDevices: Array<out AudioDeviceInfo>?) {
            scheduleRouteFix(ROUTE_DEVICE_DEBOUNCE_MS)
        }

        override fun onAudioDevicesRemoved(removedDevices: Array<out AudioDeviceInfo>?) {
            scheduleRouteFix(ROUTE_DEVICE_DEBOUNCE_MS)
        }
    }

    private val communicationDeviceListener =
        AudioManager.OnCommunicationDeviceChangedListener { device ->
            // Система сама сообщила о смене устройства (подключили или убрали
            // наушники, движок WebView вернул разговорный динамик): маршрут
            // пересчитываем, чтобы звонок снова попал в гарнитуру или в
            // выбранный пользователем динамик.
            if (!callAudioActive) {
                return@OnCommunicationDeviceChangedListener
            }
            val manager = getSystemService(AUDIO_SERVICE) as? AudioManager
                ?: return@OnCommunicationDeviceChangedListener
            val actual = routeOfDevice(device)
            if (actual == plannedRoute(manager)) {
                return@OnCommunicationDeviceChangedListener
            }
            if (routeFixBudget <= 0) {
                // Бюджет поправок исчерпан: прошивка упрямо возвращает своё
                // устройство, дальше не спорим — иначе звонок превращается в
                // бесконечное переключение аудио-маршрута.
                return@OnCommunicationDeviceChangedListener
            }
            Log.i(TAG, "звук звонка: система переключила на ${actual.ifEmpty { "не выбрано" }}")
            // Даём системе договорить смену и возвращаем нужный маршрут:
            // не чаще раза в ROUTE_FIX_MS — иначе слушатель и
            // setCommunicationDevice зациклятся друг на друге.
            scheduleRouteFix(ROUTE_FIX_DELAY_MS)
        }

    /** Включает разговорный режим и вешает слушатели аудиоустройств. */
    private fun beginCallAudio() {
        val manager = getSystemService(AUDIO_SERVICE) as? AudioManager ?: return
        if (callAudioActive) {
            applyCallRouting()
            return
        }
        callAudioActive = true
        routeFixAt = 0L
        routeFixBudget = ROUTE_FIX_MAX
        try {
            manager.mode = AudioManager.MODE_IN_COMMUNICATION
            manager.registerAudioDeviceCallback(
                audioDeviceCallback,
                Handler(Looper.getMainLooper())
            )
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                manager.addOnCommunicationDeviceChangedListener(
                    audioExecutor,
                    communicationDeviceListener
                )
            }
        } catch (error: Exception) {
            Log.w(TAG, "разговорный режим звука недоступен", error)
        }
        applyCallRouting()
        scheduleRouteRetries()
    }

    /**
     * Повторяет выбор маршрута после старта звонка: звук WebView поднимается
     * с задержкой и сам возвращает разговорный динамик, поэтому одного раннего
     * setCommunicationDevice мало.
     */
    private fun scheduleRouteRetries() {
        routeHandler.removeCallbacks(routeFixRunnable)
        for (delay in ROUTE_RETRY_MS) {
            if (routeFixBudget <= 0) {
                break
            }
            routeFixBudget -= 1
            routeHandler.postDelayed(routeFixRunnable, delay)
        }
    }

    /**
     * Ставит отложенную поправку маршрута: не чаще раза в ROUTE_FIX_MS и только
     * пока не исчерпан бюджет поправок на этот звонок.
     */
    private fun scheduleRouteFix(delayMs: Long) {
        if (!callAudioActive || routeFixBudget <= 0) {
            return
        }
        val now = SystemClock.uptimeMillis()
        if (routeFixAt != 0L && now - routeFixAt < ROUTE_FIX_MS) {
            return
        }
        routeFixAt = now
        routeFixBudget -= 1
        routeHandler.postDelayed(routeFixRunnable, delayMs)
    }

    /** Снимает отложенные повторы маршрутизации. */
    private fun cancelRouteRetries() {
        routeHandler.removeCallbacks(routeFixRunnable)
    }

    /** Маршрут по типу аудиоустройства: «speaker», «earpiece», «headset» или "". */
    private fun routeOfDevice(device: AudioDeviceInfo?): String {
        val type = device?.type ?: return ""
        if (type == AudioDeviceInfo.TYPE_BUILTIN_SPEAKER) {
            return ROUTE_SPEAKER
        }
        if (type == AudioDeviceInfo.TYPE_BUILTIN_EARPIECE) {
            return ROUTE_EARPIECE
        }
        if (isHeadsetType(type)) {
            return ROUTE_HEADSET
        }
        return ""
    }

    /**
     * Типы устройств, которые считаются гарнитурой для звонка: Bluetooth SCO,
     * Bluetooth LE, проводные наушники и USB-гарнитура. Медиа-профиль
     * Bluetooth (A2DP) сюда не входит: колонка, часы или наушники без
     * гарнитурного профиля звонок не принимают, а из-за A2DP оболочка считала
     * гарнитуру подключённой всегда и не давала выбрать основной динамик.
     */
    private fun isHeadsetType(type: Int): Boolean {
        if (type == AudioDeviceInfo.TYPE_BLUETOOTH_SCO ||
            type == AudioDeviceInfo.TYPE_WIRED_HEADSET ||
            type == AudioDeviceInfo.TYPE_WIRED_HEADPHONES ||
            type == AudioDeviceInfo.TYPE_USB_HEADSET
        ) {
            return true
        }
        return Build.VERSION.SDK_INT >= Build.VERSION_CODES.S &&
            type == AudioDeviceInfo.TYPE_BLE_HEADSET
    }

    /**
     * Устройства, которые система отдаёт звонку: на Android 12+ — доступные
     * устройства связи, на старых версиях — выходные устройства.
     */
    private fun callOutputDevices(manager: AudioManager): List<AudioDeviceInfo> {
        return try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                manager.availableCommunicationDevices.toList()
            } else {
                manager.getDevices(AudioManager.GET_DEVICES_OUTPUTS).toList()
            }
        } catch (error: Exception) {
            Log.w(TAG, "список аудиоустройств недоступен", error)
            emptyList()
        }
    }

    /**
     * Подключена ли гарнитура, которая реально может принять звонок. На
     * Android 12+ проверяется список устройств связи: медиа-устройства (A2DP)
     * и «пустые» профили туда не попадают. На старых версиях дополнительно
     * учитывается активный Bluetooth SCO.
     */
    @Suppress("DEPRECATION")
    private fun hasExternalHeadset(manager: AudioManager): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.S && manager.isBluetoothScoOn) {
            return true
        }
        return callOutputDevices(manager).any { isHeadsetType(it.type) }
    }

    /**
     * Куда должен идти звук звонка: подключённая гарнитура важнее выбора
     * кнопки, без гарнитуры — выбранный динамик (по умолчанию основной).
     */
    private fun plannedRoute(manager: AudioManager): String {
        if (hasExternalHeadset(manager)) {
            return ROUTE_HEADSET
        }
        return if (preferMainSpeaker) ROUTE_SPEAKER else ROUTE_EARPIECE
    }

    /** Что реально выбрано в системе: «speaker», «earpiece» или «headset». */
    @Suppress("DEPRECATION")
    private fun currentRoute(manager: AudioManager): String {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            val device = try {
                manager.communicationDevice
            } catch (error: Exception) {
                Log.w(TAG, "не удалось прочитать устройство связи", error)
                null
            }
            val actual = routeOfDevice(device)
            if (actual.isNotEmpty()) {
                return actual
            }
            return plannedRoute(manager)
        }
        if (manager.isBluetoothScoOn) {
            return ROUTE_HEADSET
        }
        if (hasExternalHeadset(manager) && !manager.isSpeakerphoneOn) {
            return ROUTE_HEADSET
        }
        return if (manager.isSpeakerphoneOn) ROUTE_SPEAKER else ROUTE_EARPIECE
    }

    /** Запоминает выбор «основной динамик / разговорный» и применяет его. */
    private fun setMainSpeakerEnabled(enabled: Boolean) {
        preferMainSpeaker = enabled
        if (callAudioActive) {
            // Ручной выбор пользователя важнее исчерпанного бюджета поправок.
            routeFixAt = 0L
            routeFixBudget = ROUTE_FIX_MAX
            applyCallRouting()
            // Некоторые прошивки применяют выбор с задержкой: подтверждаем.
            scheduleRouteFix(ROUTE_FIX_DELAY_MS)
        }
    }

    /**
     * Выбирает устройство звонка: гарнитура (Bluetooth, проводная, USB) всегда
     * в приоритете, иначе — основной динамик или разговорный по выбору
     * пользователя (`preferMainSpeaker`).
     */
    @Suppress("DEPRECATION")
    private fun applyCallRouting() {
        if (routingInProgress) {
            return
        }
        val manager = getSystemService(AUDIO_SERVICE) as? AudioManager ?: return
        routingInProgress = true
        try {
            if (callAudioActive && manager.mode == AudioManager.MODE_NORMAL) {
                // Система или движок WebView вернули обычный режим: без
                // разговорного режима выбор устройства связи не действует.
                manager.mode = AudioManager.MODE_IN_COMMUNICATION
            }
            val route = plannedRoute(manager)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                val actual = routeOfDevice(manager.communicationDevice)
                if (actual == route) {
                    // Нужное устройство уже выбрано: лишний вызов только
                    // дёргает слушатель смены устройства.
                    return
                }
                val devices = manager.availableCommunicationDevices
                val chosen = when (route) {
                    ROUTE_HEADSET -> devices.firstOrNull {
                        it.type == AudioDeviceInfo.TYPE_BLUETOOTH_SCO
                    } ?: devices.firstOrNull {
                        it.type == AudioDeviceInfo.TYPE_BLE_HEADSET
                    } ?: devices.firstOrNull {
                        it.type == AudioDeviceInfo.TYPE_WIRED_HEADSET ||
                            it.type == AudioDeviceInfo.TYPE_WIRED_HEADPHONES ||
                            it.type == AudioDeviceInfo.TYPE_USB_HEADSET
                    } ?: devices.firstOrNull {
                        it.type == AudioDeviceInfo.TYPE_BUILTIN_SPEAKER
                    }
                    ROUTE_SPEAKER -> devices.firstOrNull {
                        it.type == AudioDeviceInfo.TYPE_BUILTIN_SPEAKER
                    } ?: fallbackOutput(manager, AudioDeviceInfo.TYPE_BUILTIN_SPEAKER)
                    else -> devices.firstOrNull {
                        it.type == AudioDeviceInfo.TYPE_BUILTIN_EARPIECE
                    } ?: fallbackOutput(manager, AudioDeviceInfo.TYPE_BUILTIN_EARPIECE)
                }
                if (chosen == null) {
                    Log.w(TAG, "звук звонка: $route -> устройство не найдено")
                    return
                }
                val routed = try {
                    manager.setCommunicationDevice(chosen)
                } catch (error: Exception) {
                    Log.w(TAG, "не удалось выбрать устройство связи", error)
                    false
                }
                Log.i(
                    TAG,
                    "звук звонка: $route -> тип ${chosen.type}, удачно=$routed, " +
                        "сейчас=${actual.ifEmpty { "не выбрано" }}"
                )
                if (routed) {
                    return
                }
                // Часть прошивок не слушает setCommunicationDevice. Устаревший
                // isSpeakerphoneOn здесь не трогаем: на Android 12+ он
                // конфликтует с setCommunicationDevice, сам меняет аудио-маршрут
                // и через слушатель запускает бесконечное переключение звука
                // (телефон начинает подтормаживать). Вместо этого — одна
                // отложенная повторная попытка в пределах бюджета поправок.
                scheduleRouteFix(ROUTE_FIX_DELAY_MS)
                return
            }
            val outputs = manager.getDevices(AudioManager.GET_DEVICES_OUTPUTS)
            val bluetooth = outputs.any {
                it.type == AudioDeviceInfo.TYPE_BLUETOOTH_SCO
            }
            val wired = outputs.any {
                it.type == AudioDeviceInfo.TYPE_WIRED_HEADSET ||
                    it.type == AudioDeviceInfo.TYPE_WIRED_HEADPHONES ||
                    it.type == AudioDeviceInfo.TYPE_USB_HEADSET
            }
            if (bluetooth) {
                manager.isSpeakerphoneOn = false
                manager.startBluetoothSco()
                manager.isBluetoothScoOn = true
            } else if (wired) {
                manager.isSpeakerphoneOn = false
                manager.isBluetoothScoOn = false
            } else {
                // Разговорный режим без гарнитуры: громкая связь по выбору.
                manager.isBluetoothScoOn = false
                manager.isSpeakerphoneOn = preferMainSpeaker
            }
        } catch (error: Exception) {
            Log.w(TAG, "маршрутизация звука звонка не удалась", error)
        } finally {
            routingInProgress = false
        }
    }

    /** Запасной поиск устройства вывода, если его нет в списке для связи. */
    private fun fallbackOutput(manager: AudioManager, type: Int): AudioDeviceInfo? {
        return try {
            manager.getDevices(AudioManager.GET_DEVICES_OUTPUTS)
                .firstOrNull { it.type == type }
        } catch (error: Exception) {
            Log.w(TAG, "список аудиоустройств недоступен", error)
            null
        }
    }

    /** Возвращает обычный режим звука после звонка. */
    @Suppress("DEPRECATION")
    private fun endCallAudio() {
        if (!callAudioActive) {
            return
        }
        callAudioActive = false
        cancelRouteRetries()
        // Следующий звонок начинается с основного динамика, как и раньше.
        preferMainSpeaker = true
        routeFixAt = 0L
        routeFixBudget = ROUTE_FIX_MAX
        val manager = getSystemService(AUDIO_SERVICE) as? AudioManager ?: return
        try {
            manager.unregisterAudioDeviceCallback(audioDeviceCallback)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                manager.removeOnCommunicationDeviceChangedListener(communicationDeviceListener)
                manager.clearCommunicationDevice()
            } else {
                manager.stopBluetoothSco()
                manager.isBluetoothScoOn = false
                manager.isSpeakerphoneOn = false
            }
            manager.mode = AudioManager.MODE_NORMAL
        } catch (error: Exception) {
            Log.w(TAG, "не удалось вернуть обычный режим звука", error)
        }
    }

    // -------------------------- Мини-окно (PiP) ----------------------------- //

    /** Включён ли на телефоне режим «картинка в картинке». */
    private fun pipSupported(): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) {
            return false
        }
        return packageManager.hasSystemFeature(PackageManager.FEATURE_PICTURE_IN_PICTURE)
    }

    /** Сворачивает приложение в мини-окно с текущим видео. */
    private fun enterPipMode(): Boolean {
        if (!pipSupported()) {
            return false
        }
        return try {
            val params = PictureInPictureParams.Builder()
                .setAspectRatio(Rational(16, 9))
                .build()
            enterPictureInPictureMode(params)
        } catch (error: Exception) {
            Log.w(TAG, "мини-окно не открылось", error)
            false
        }
    }

    override fun onPictureInPictureModeChanged(
        isInPictureInPictureMode: Boolean,
        newConfig: Configuration?
    ) {
        super.onPictureInPictureModeChanged(isInPictureInPictureMode, newConfig)
        if (isInPictureInPictureMode) {
            if (::overlay.isInitialized) {
                overlay.visibility = View.GONE
            }
        }
        if (::webView.isInitialized) {
            val flag = if (isInPictureInPictureMode) "true" else "false"
            webView.evaluateJavascript(
                "window.garnySetPip && window.garnySetPip($flag)",
                null
            )
        }
        Log.i(TAG, "мини-окно: $isInPictureInPictureMode")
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
     * объявляет файлы ссылками `/api/files/<id>/content`, а картинки чата —
     * ссылками `/api/chat/images/<id>`, поэтому чужие адреса и `file://` сюда
     * попасть не могут.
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
        return (target.path ?: "").startsWith("/api/files/") ||
            (target.path ?: "").startsWith("/api/chat/images/")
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

        @JavascriptInterface
        fun startCallAudio(): Boolean {
            runOnUiThread { beginCallAudio() }
            return true
        }

        @JavascriptInterface
        fun stopCallAudio(): Boolean {
            runOnUiThread { endCallAudio() }
            return true
        }

        /**
         * Переключает звук звонка: true — основной динамик, false — «у уха».
         * Возвращает получившийся маршрут: «speaker», «earpiece» или «headset»
         * (гарнитура всегда важнее выбора кнопки).
         */
        @JavascriptInterface
        fun setMainSpeaker(enabled: Boolean): String {
            preferMainSpeaker = enabled
            runOnUiThread { setMainSpeakerEnabled(enabled) }
            val manager = getSystemService(AUDIO_SERVICE) as? AudioManager
            val route = if (manager == null) ROUTE_EARPIECE else plannedRoute(manager)
            Log.i(
                TAG,
                "кнопка звука: основной динамик=$enabled, маршрут=$route, " +
                    "гарнитура=${manager?.let { hasExternalHeadset(it) } ?: false}"
            )
            return route
        }

        /** Текущий маршрут звонка: «speaker», «earpiece» или «headset». */
        @JavascriptInterface
        fun getAudioRoute(): String {
            val manager = getSystemService(AUDIO_SERVICE) as? AudioManager ?: return ""
            return currentRoute(manager)
        }

        @JavascriptInterface
        fun isPipSupported(): Boolean {
            return pipSupported()
        }

        @JavascriptInterface
        fun enterPip(): Boolean {
            if (!pipSupported()) {
                return false
            }
            runOnUiThread { enterPipMode() }
            return true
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
        if (customView != null) {
            hideCustomViewNow()
            return
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O && isInPictureInPictureMode) {
            // «Назад» из мини-окна закрывает приложение, как в обычных плеерах.
            finish()
            return
        }
        if (::webView.isInitialized && webView.canGoBack()) {
            webView.goBack()
            return
        }
        super.onBackPressed()
    }

    override fun onDestroy() {
        cancelRouteRetries()
        endCallAudio()
        if (customView != null) {
            hideCustomViewNow()
        }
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

        // Маршруты звука звонка — те же строки понимает app.js.
        private const val ROUTE_HEADSET = "headset"
        private const val ROUTE_SPEAKER = "speaker"
        private const val ROUTE_EARPIECE = "earpiece"

        // Не чаще раза в 700 мс поправляем маршрут, если система вернула
        // разговорный динамик при выбранном основном: слушатель устройства
        // срабатывает пачкой, а частая смена маршрута подтормаживает телефон.
        private const val ROUTE_FIX_MS = 700L

        // Пауза перед поправкой после смены устройства и после кнопки звука:
        // система успевает договорить собственную смену маршрута.
        private const val ROUTE_FIX_DELAY_MS = 250L

        // Слушатель аудиоустройств срабатывает пачкой: поправку откладываем,
        // чтобы не переключать маршрут на каждый чих системы.
        private const val ROUTE_DEVICE_DEBOUNCE_MS = 350L

        // Сколько поправок маршрута тратится на один звонок. Без лимита
        // прошивка, игнорирующая setCommunicationDevice, заставляла бы телефон
        // переключать аудио-маршрут (и подтормаживать) весь звонок.
        private const val ROUTE_FIX_MAX = 6

        // Повторы выбора маршрута после старта звонка: звук WebView поднимается
        // не сразу и может вернуть разговорный динамик.
        private val ROUTE_RETRY_MS = longArrayOf(600L, 1500L)
    }
}

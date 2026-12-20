plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("com.chaquo.python")
}

android {
    namespace = "com.garnyds.app"
    compileSdk = 35

    defaultConfig {
        applicationId = "com.garnyds.app"
        minSdk = 24
        targetSdk = 35
        versionCode = 4331
        versionName = "4.3.3.1"

        // Python-интерпретатор — нативная часть: реальные телефоны (arm64) и
        // эмуляторы на x86_64.
        ndk {
            abiFilters += listOf("arm64-v8a", "x86_64")
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro"
            )
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }

    sourceSets {
        getByName("main") {
            // Статика копируется задачей syncStaticAssets: assets/static/...
            assets.srcDir(layout.buildDirectory.dir("generated/assets"))
        }
    }

    packaging {
        resources.excludes += setOf("META-INF/*.kotlin_module", "META-INF/DEPENDENCIES")
    }

    lint {
        abortOnError = false
    }
}

chaquopy {
    defaultConfig {
        // Python 3.12: поддерживается Chaquopy 17 и совместим с pydantic 1.10.
        version = "3.12"
        pip {
            // Чистый Python + нативные колёса из репозитория Chaquopy:
            // websockets с C-ускорением не ставим, на телефоне работает wsproto.
            install("fastapi==0.115.6")
            install("pydantic==1.10.24")
            install("uvicorn==0.32.1")
            install("wsproto==1.2.0")
            install("yt-dlp==2026.11.23")
        }
    }
    sourceSets {
        getByName("main") {
            // Каталог готовит задача syncPythonSources (см. ниже).
            srcDirs("build/generated/python")
        }
    }
}

/**
 * Копирует Python-модули приложения (файлы .py из ../app и подпакеты вроде
 * cinema_aggregator) и оболочку APK в один каталог: Chaquopy упаковывает его
 * содержимое в assets/chaquopy и добавляет в sys.path, поэтому `import main`,
 * `import games` и `import cinema_aggregator` работают как на настольной версии.
 *
 * `include("*.py")` не рекурсивный: без отдельного шаблона на подкаталоги
 * пакет cinema_aggregator (и providers внутри него) в APK не попадал, и на
 * смартфоне каталог отвечал «No module named 'cinema_aggregator'».
 */
val syncPythonSources = tasks.register<Copy>("syncPythonSources") {
    from(rootProject.file("../app")) {
        include("*.py")
        include("cinema_aggregator/**/*.py")
        exclude("**/__pycache__/**")
        exclude("**/*.pyc")
    }
    from(layout.projectDirectory.dir("src/main/python_shell")) {
        include("*.py")
    }
    into(layout.buildDirectory.dir("generated/python"))
}

/** Копирует интерфейс (HTML/CSS/JS/картинки) в assets/static. */
val syncStaticAssets = tasks.register<Copy>("syncStaticAssets") {
    from(rootProject.file("../app/static"))
    into(layout.buildDirectory.dir("generated/assets/static"))
}

// Задачи Chaquopy и AGP, которым нужны подготовленные каталоги. Список задан по
// именам: типы Chaquopy меняются между версиями, а имена стабильны.
val syncConsumers = setOf(
    "mergeDebugAssets",
    "mergeReleaseAssets",
    "generateDebugPythonSourceAssets",
    "generateReleasePythonSourceAssets",
    "generateDebugPythonMiscAssets",
    "generateReleasePythonMiscAssets",
    "mergeDebugPythonSources",
    "mergeReleasePythonSources",
)

// dependsOn у preBuild в ленивой конфигурации срабатывает не всегда (preBuild
// может оказаться UP-TO-DATE до того, как блок будет выполнен), поэтому задачи
// копирования подключаются прямо к тем задачам, которые читают результат.
tasks.configureEach {
    if (name in syncConsumers) {
        dependsOn(syncPythonSources, syncStaticAssets)
    }
}

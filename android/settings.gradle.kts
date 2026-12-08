// Проект смартфонной сборки GarnyDS: WebView + встроенный Python-сервер
// (Chaquopy). Настольная версия собирается из корня репозитория (GarnyDS.spec).
pluginManagement {
    repositories {
        google()
        mavenCentral()
        gradlePluginPortal()
    }
}

dependencyResolutionManagement {
    repositoriesMode.set(RepositoriesMode.FAIL_ON_PROJECT_REPOS)
    repositories {
        google()
        mavenCentral()
    }
}

rootProject.name = "GarnyDS"
include(":app")

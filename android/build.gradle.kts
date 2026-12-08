// Версии подобраны под JDK 17 и Gradle 8.11.1 (см. tools/android_setup.ps1):
// AGP 8.9 требует Gradle 8.11+, Chaquopy 17.2 работает с AGP 7.3–9.5.
plugins {
    id("com.android.application") version "8.9.2" apply false
    id("org.jetbrains.kotlin.android") version "2.1.0" apply false
    id("com.chaquo.python") version "17.2.0" apply false
}

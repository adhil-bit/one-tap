// Not part of edgeflow: a page of text boxes used by the emulator typing test
// (tools/ci_android_typing.py). It writes what the boxes contain to logcat.
plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "dev.edgeflow.typingtest"
    compileSdk = 34
    defaultConfig {
        applicationId = "dev.edgeflow.typingtest"
        minSdk = 24
        targetSdk = 34
        versionCode = 1
        versionName = "1"
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }
    lint { abortOnError = false }
}

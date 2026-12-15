plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "dev.edgeflow"
    compileSdk = 34

    defaultConfig {
        applicationId = "dev.edgeflow"
        // API 24 (Android 7.0) is enough: dispatchGesture landed in 24, the
        // accessibility overlay in 22 and AudioTrack.Builder in 23.
        minSdk = 24
        targetSdk = 34
        versionCode = (System.getenv("EDGEFLOW_VERSION_CODE") ?: "1").toInt()
        versionName = System.getenv("EDGEFLOW_VERSION_NAME") ?: "0.1.0"
    }

    // A release build is signed with the CI keystore when one is supplied, and
    // falls back to the debug key so `assembleRelease` always produces an APK.
    // An unset OR empty variable means "no release keystore": GitHub Actions
    // passes "" for a missing step output, which used to create a signing
    // config pointing at an empty path and broke assembleRelease.
    val keystorePath = System.getenv("EDGEFLOW_KEYSTORE")?.takeIf { it.isNotBlank() }

    // One committed key for sideload builds. CI used to generate a throwaway
    // debug keystore per run, so a new APK could never install over the old one
    // ("App not installed"). This key is for sideloading only - a Play upload
    // should supply its own keystore through EDGEFLOW_KEYSTORE.
    val sideloadStore = rootProject.file("sideload/edgeflow-sideload.p12")

    signingConfigs {
        create("sideload") {
            storeFile = sideloadStore
            storeType = "PKCS12"
            storePassword = "edgeflow"
            keyAlias = "edgeflow"
            keyPassword = "edgeflow"
            enableV1Signing = true
            enableV2Signing = true
        }
        if (keystorePath != null) {
            create("fromenv") {
                storeFile = file(keystorePath)
                storePassword = System.getenv("EDGEFLOW_STORE_PASSWORD")
                keyAlias = System.getenv("EDGEFLOW_KEY_ALIAS")
                keyPassword = System.getenv("EDGEFLOW_KEY_PASSWORD")
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            isShrinkResources = false
            signingConfig = if (keystorePath != null) {
                signingConfigs.getByName("fromenv")
            } else {
                signingConfigs.getByName("sideload")
            }
        }
        debug {
            applicationIdSuffix = ".debug"
            signingConfig = signingConfigs.getByName("sideload")
        }
    }

    // the web viewer for "from anywhere" (shared with the PC and GitHub Pages)
    sourceSets {
        getByName("main") {
            assets.srcDir("../../edgeflow/web")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
    }
    lint {
        abortOnError = false
        checkReleaseBuilds = false
    }
    packaging {
        resources.excludes += setOf("META-INF/*.kotlin_module")
    }
}

// Deliberately tiny: no Play services, no sign-in, no analytics, no AndroidX.
// ZXing core is a pure-Java QR decoder (offline, Apache-2.0) for the in-app
// scanner.
dependencies {
    implementation("com.google.zxing:core:3.5.3")
}

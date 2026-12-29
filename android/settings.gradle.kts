pluginManagement {
    repositories {
        google()
        mavenCentral()
        gradlePluginPortal()
    }
}
dependencyResolutionManagement {
    repositories {
        google()
        mavenCentral()
    }
}
rootProject.name = "edgeflow"
include(":app")
// only for tools/ci_android_typing.py: text boxes that report what was typed
include(":typingtest")

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

// Set by CI: the payload's VERSION (e.g. 20261210-c3c24e8) and a growing build number.
val payloadVersion = (System.getenv("SOLO_NG_VERSION") ?: "dev").trim()
val buildNumber = (System.getenv("GITHUB_RUN_NUMBER") ?: "1").toInt()

android {
    namespace = "com.solong.setup"
    compileSdk = 35

    defaultConfig {
        applicationId = "com.solong.setup"
        minSdk = 26
        targetSdk = 35
        versionCode = buildNumber
        versionName = payloadVersion
    }

    signingConfigs {
        create("release") {
            val ks = System.getenv("SIGNING_KEYSTORE_FILE")
            if (ks != null && file(ks).exists()) {
                storeFile = file(ks)
                storePassword = System.getenv("SIGNING_STORE_PASSWORD")
                keyAlias = System.getenv("SIGNING_KEY_ALIAS") ?: "solo-ng"
                keyPassword = System.getenv("SIGNING_KEY_PASSWORD") ?: System.getenv("SIGNING_STORE_PASSWORD")
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            val rel = signingConfigs.getByName("release")
            signingConfig = if (rel.storeFile != null) rel else signingConfigs.getByName("debug")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
        isCoreLibraryDesugaringEnabled = true
    }
    kotlinOptions { jvmTarget = "17" }

    packaging {
        resources.excludes += listOf(
            "META-INF/versions/**", "META-INF/DEPENDENCIES", "META-INF/LICENSE*", "META-INF/NOTICE*",
            "META-INF/*.kotlin_module", "META-INF/INDEX.LIST", "META-INF/BCKEY.*", "META-INF/BC*.SF",
        )
    }
    androidResources { noCompress += listOf("gz") }
}

dependencies {
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.10.2")
    implementation("com.hierynomus:sshj:0.40.0")
    implementation("org.bouncycastle:bcprov-jdk18on:1.80")
    implementation("org.slf4j:slf4j-nop:2.0.17")
    coreLibraryDesugaring("com.android.tools:desugar_jdk_libs:2.1.5")
}

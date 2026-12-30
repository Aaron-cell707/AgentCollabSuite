fn main() {
    let attrs = tauri_build::Attributes::new().app_manifest(
        tauri_build::AppManifest::new().commands(&["set_widget_expanded", "open_full_hud"]),
    );
    tauri_build::try_build(attrs).expect("failed to run tauri-build");
}

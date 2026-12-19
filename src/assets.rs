//! The application runs from one executable. Keep bundle order here and
//! document structure, including the script tags, in web/index.html.
use crate::App;
use axum::http::header;
use axum::response::Html;
use axum::routing::get;
use axum::Router;
const SCRIPT: &str = "text/javascript; charset=utf-8";
const STYLE: &str = "text/css; charset=utf-8";

macro_rules! bundle {
    ($mime:expr, $separator:literal, $($file:literal),+ $(,)?) => {
        get(|| async {
            ([(header::CONTENT_TYPE, $mime)],
             concat!($(include_str!(concat!("../web/", $file)), $separator,)+))
        })
    };
}

pub fn routes() -> Router<App> {
    Router::new()
        .route(
            "/",
            get(|| async { Html(include_str!("../web/index.html")) }),
        )
        .route("/vue.js", bundle!(SCRIPT, "", "vue.js"))
        .route("/icons.js", bundle!(SCRIPT, "", "icons.js"))
        .route("/admin.js", bundle!(SCRIPT, "", "admin.js"))
        .route("/filters.js", bundle!(SCRIPT, "", "filters.js"))
        .route("/search.js", bundle!(SCRIPT, "", "search.js"))
        .route(
            "/style.css",
            bundle!(
                STYLE,
                "\n",
                "style.css",
                "pages.css",
                "filters.css",
                "search.css",
                "visual.css",
                "library.css",
                "portable.css",
                "collections.css",
                "operations.css",
                "photo-admin.css",
                "spaces.css",
                "photos.css",
                "feedback.css",
                "workspace.css",
                "remote.css",
            ),
        )
        .route(
            "/app.js",
            bundle!(
                SCRIPT,
                "\n;\n",
                "hash.js",
                "client.js",
                "feedback.js",
                "selection.js",
                "uploads.js",
                "intake.js",
                "background.js",
                "jobs.js",
                "library.js",
                "operations.js",
                "remote.js",
                "portable.js",
                "collections.js",
                "world.js",
                "vision.js",
                "visual.js",
                "photo-admin.js",
                "spaces.js",
                "photos.js",
                "navigation.js",
                "preferences.js",
                "tasks.js",
                "app.js",
            ),
        )
        .route(
            "/licenses",
            get(|| async {
                concat!(
                    "Vue\n",
                    include_str!("../web/VUE-LICENSE"),
                    "\nLucide\n",
                    include_str!("../web/LUCIDE-LICENSE"),
                    "\nTesseract.js, Tesseract core, chi_sim and eng\n",
                    include_str!("../web/ocr/LICENSE.md"),
                    include_str!("../web/ocr/CORE-LICENSE"),
                    "\nrusty_v8 142.2.0 (denoland/rusty_v8 v142.2.0)\n",
                    include_str!("../tools/licenses/rusty-v8-LICENSE"),
                    "\nV8 14.2.231.17 (denoland/v8 d86ca95b57fb8a0e6dc8c5951a78adc9b8832512)\n",
                    include_str!("../tools/licenses/V8-LICENSE")
                )
            }),
        )
}

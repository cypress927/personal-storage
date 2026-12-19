use super::*;
use crate::core::token;
use std::path::PathBuf;

struct Instance(PathBuf);
impl Instance {
    fn new(directory: &str) -> Self {
        let root = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join(directory)
            .join(token());
        fs::create_dir_all(root.join("objects")).unwrap();
        fs::create_dir(root.join("maintenance")).unwrap();
        Self(root)
    }

    fn ffmpeg(&self) -> std::process::Command {
        let executable = if cfg!(windows) {
            "ffmpeg.exe"
        } else {
            "ffmpeg"
        };
        std::process::Command::new(self.0.parent().unwrap().join("helpers").join(executable))
    }
}
impl Drop for Instance {
    fn drop(&mut self) {
        fs::remove_dir_all(&self.0).unwrap();
    }
}

#[test]
fn rotation_gps_and_time_follow_the_displayed_video_not_the_cover() {
    let raw = json!({
        "format":{"tags":{"com.apple.quicktime.location.ISO6709":"+32.515-125.12+051.3/",
            "com.apple.quicktime.creationdate":"2024-02-29T10:15:02+0800",
            "make":"Example","model":"Example phone"}},
        "streams":[
            {"codec_type":"video","disposition":{"attached_pic":1}},
            {"codec_type":"audio"},
            {"codec_type":"video","duration":"5.25","width":1920,"height":1080,
             "side_data_list":[{"rotation":-90}]}
        ]
    });
    let info = properties(&raw).unwrap();
    assert!(info.audio);
    assert_eq!(
        info.metadata,
        json!({"width":1080,"height":1920,"duration":5.25,
        "taken":"2024-02-29T10:15","camera":"Example phone","lat":32.515,"lng":-125.12})
    );
    assert!(coordinates("+91.01+155.12/").is_none());
    assert!(coordinates("经纬度").is_none());
    assert!(properties(&json!({"streams":[{"codec_type":"audio"}]})).is_err());
}

#[test]
fn samples_are_ordered_bounded_and_do_not_seek_past_the_end() {
    assert!(is_video("片段.MOV") && is_video("old.mp4.webm"));
    assert!(!is_video("test.mov.txt") && !is_video("mp4"));
    for duration in [0.01, 1., 1.1, 8., 1800., 36000.] {
        let times = samples(duration).collect::<Vec<_>>();
        assert_eq!(times.first(), Some(&0.));
        assert!(times.len() <= MAX_FRAMES);
        assert!(times.windows(2).all(|v| v[0] < v[1]));
        assert!(times.last().unwrap() < &duration);
    }
}

#[test]
fn missing_tools_non_objects_and_failed_cleanup_have_closed_boundaries() {
    let app = Instance::new(".work/tmp");
    let root = &app.0;
    let work = root.join("maintenance");
    let path = root.join("objects/test");
    fs::write(&path, b"not a video").unwrap();
    assert!(Work::new(root, root.join("objects/../objects/test").as_path()).is_err());
    let owned = work.join(format!("video-{}", token()));
    let unknown = work.join("video-home");
    fs::create_dir(&owned).unwrap();
    fs::create_dir(&unknown).unwrap();
    cleanup(root).unwrap();
    assert!(!owned.exists() && unknown.exists());
    assert!(!available(root, false));
    assert!(metadata(root, &path).unwrap_err().1.contains("FFprobe"));
    assert_eq!(fs::read_dir(&work).unwrap().count(), 1);
}

#[test]
#[ignore = "Requires python3 -B tools/media.py --directory .work/media"]
fn real_decoding_discards_frames_even_if_inference_fails() -> Result<()> {
    let app = Instance::new(".work/media");
    let root = &app.0;
    assert!(available(root, false));
    let path = root.join("objects/movie");
    assert!(app
        .ffmpeg()
        .args([
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=d=2.5:s=640x360",
            "-metadata",
            "location=+32.515-125.12/",
            "-c:v",
            "mpeg4",
            "-f",
            "mp4"
        ])
        .arg(&path)
        .status()?
        .success());
    let data = metadata(root, &path)?;
    assert_eq!(data["width"], 640);
    assert!(data["lat"].is_number());
    assert_eq!(transcribe(root, &path, || Ok(true))?, json!([]));
    let bytes = poster(root, &path)?;
    assert!(bytes.starts_with(&[0xff, 0xd8]));
    let mut times = vec![];
    frames(root, &path, |time, frame| {
        assert!(frame.is_file());
        times.push(time);
        Ok(())
    })?;
    assert_eq!(times.len(), 3);
    assert!(frames(root, &path, |_, _| err("已暂停")).is_err());
    assert_eq!(fs::read_dir(root.join("maintenance"))?.count(), 0);
    fs::write(&path, "ffconcat version 1.0\nfile 'ignored.mp4'\n")?;
    assert!(metadata(root, &path).is_err());
    Ok(())
}

#[test]
#[ignore = "Requires video and speech tools plus the public sample in docs/视频分析工具.md"]
fn real_speech_transcribes_and_cleans_up_after_cancellation() -> Result<()> {
    let app = Instance::new(".work/media");
    let root = &app.0;
    assert!(available(root, true));
    let path = root.join("objects/movie");
    assert!(app
        .ffmpeg()
        .args([
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=d=11:s=320x180",
            "-i"
        ])
        .arg(root.parent().unwrap().join("speech.wav"))
        .args(["-c:v", "mpeg4", "-c:a", "aac", "-f", "mp4"])
        .arg(&path)
        .status()?
        .success());
    assert!(transcribe(root, &path, || Ok(false)).is_err());
    assert_eq!(fs::read_dir(root.join("maintenance"))?.count(), 0);
    let transcript = transcribe(root, &path, || Ok(true))?;
    assert!(transcript.as_array().unwrap().iter().any(|v| v["time"]
        .as_f64()
        .is_some_and(|time| time >= 0.)
        && v["text"]
            .as_str()
            .unwrap()
            .to_lowercase()
            .contains("country")));
    assert_eq!(fs::read_dir(root.join("maintenance"))?.count(), 0);
    Ok(())
}

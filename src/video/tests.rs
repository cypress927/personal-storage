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

    fn media() -> Self {
        let assets = std::env::var("CLOUD_DRIVE_TEST_ASSETS").ok();
        Self::new(assets.as_deref().unwrap_or(".work/media"))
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
fn speech_uses_the_model_beside_the_visual_models_only() -> Result<()> {
    let app = Instance::new(".work/tmp");
    let root = app.0.join("data");
    let helpers = app.0.join("helpers");
    let models = app.0.join("models");
    fs::create_dir_all(root.join("objects"))?;
    fs::create_dir(root.join("maintenance"))?;
    fs::create_dir(&helpers)?;
    fs::create_dir(&models)?;
    for name in ["ffmpeg", "ffprobe", "whisper-cli"] {
        let exe = helpers.join(format!("{name}{}", std::env::consts::EXE_SUFFIX));
        fs::write(&exe, b"tool")?;
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            fs::set_permissions(exe, fs::Permissions::from_mode(0o700))?;
        }
    }
    let source = root.join("objects/movie");
    fs::write(&source, b"movie")?;
    let work = Work::new(&root, &source)?;
    fs::write(helpers.join("ggml-base.bin"), b"wrong directory")?;
    assert!(available(&root, false));
    assert!(!available(&root, true));
    assert!(work
        .speech()
        .unwrap_err()
        .1
        .contains("models/ggml-base.bin"));
    let model = models.join("ggml-base.bin");
    fs::write(&model, b"")?;
    assert!(!available(&root, true));
    fs::write(&model, b"model")?;
    assert!(available(&root, true));
    assert_eq!(work.speech()?.get_args().nth(1), Some(model.as_os_str()));
    Ok(())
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
        assert!(times.len() <= 8);
        assert!(times.windows(2).all(|v| v[0] < v[1]));
        assert!(times.last().unwrap() < &duration);
    }
}

#[test]
fn dense_sampling_bounds_cost_without_truncating_long_clips() {
    for step in [1, 2, 5] {
        for duration in [0.04, 1., 1.001, 3.5, 7200., 43200., 43200.01, 604800.] {
            let (interval, count) = scan::plan(duration, step).unwrap();
            assert!((1..=MAX_SAMPLES).contains(&count));
            assert!(interval >= step);
            assert!((count as u64 - 1) as f64 * (interval as f64) < duration);
            assert!(count as f64 * (interval as f64) >= duration);
        }
    }
    assert_eq!(scan::plan(7200., 1).unwrap(), (1, 7200));
    assert_eq!(scan::plan(604800., 1).unwrap(), (14, 43200));
    assert!(scan::plan(5., 0).is_err());
    assert!(scan::plan(5., 3).is_err());
}

#[test]
fn delayed_video_track_uses_playback_timestamps_not_just_the_duration() {
    let mut raw = json!({
        "format":{"start_time":"1.0","duration":"8.0"},
        "streams":[{"codec_type":"video","width":64,"height":36,
            "start_time":"3.0","duration":"5.0"}]
    });
    let info = properties(&raw).unwrap();
    assert_eq!(info.duration, 7.);
    assert!(info.has_video_duration);
    // In some containers only the total duration is provided. An audio
    // track can continue after the last frame, without a damaged video.
    raw["streams"][0]["duration"] = json!("N/A");
    let info = properties(&raw).unwrap();
    assert_eq!(info.duration, 8.);
    assert!(!info.has_video_duration);
}

#[test]
#[ignore = "Requires python3 -B tools/media.py --directory .work/media"]
fn real_visual_scan_matches_displayed_frame_at_boundaries_and_drops_all_temps() -> Result<()> {
    let app = Instance::media();
    let root = &app.0;
    let path = root.join("objects/movie");
    // 1 fps. Red at 0 and 1, green from 2, blue from 3 until the end.
    let movie = concat!(
        "color=c=red:size=64x36:rate=1:duration=4,",
        "drawbox=color=lime:t=fill:enable='eq(t,2)',",
        "drawbox=color=blue:t=fill:enable='eq(t,3)'"
    );
    let generate = |path: &Path, source: &str| -> Result<()> {
        assert!(app
            .ffmpeg()
            .args([
                "-v", "error", "-f", "lavfi", "-i", source, "-c:v", "mpeg4", "-q:v", "1", "-f",
                "mp4"
            ])
            .arg(path)
            .status()?
            .success());
        Ok(())
    };
    generate(&path, movie)?;
    let color = |t: f64, rgb: &[u8]| {
        let channel = if t < 2. {
            0
        } else if t < 3. {
            1
        } else {
            2
        };
        assert!(rgb[channel] > 220, "wrong color at {t}: {:?}", &rgb[..3]);
    };
    for step in [1, 2, 5] {
        let mut times = Vec::new();
        scan(
            root,
            &path,
            step,
            || Ok(true),
            |t, rgb| {
                assert_eq!(rgb.len(), 32 * 32 * 3);
                color(t, rgb);
                times.push(t);
                Ok(())
            },
        )?;
        assert_eq!(
            times,
            (0..4)
                .step_by(step as usize)
                .map(f64::from)
                .collect::<Vec<_>>()
        );
    }
    let mut refined = vec![];
    near(
        root,
        &path,
        2.,
        0.8,
        || Ok(true),
        |t, rgb| {
            color(t, rgb);
            refined.push(t);
            Ok(())
        },
    )?;
    assert_eq!(refined.len(), 9);
    assert_eq!(refined[4], 2.);
    keyframes(root, &path, &[0., 1.8, 2., 3.8], |t, path| {
        color(t, image::open(path).unwrap().to_rgb8().as_raw());
        Ok(())
    })?;
    assert!(keyframes(root, &path, &[1., 0.], |_, _| Ok(())).is_err());
    assert!(keyframes(root, &path, &[0.; MAX_FRAMES + 1], |_, _| Ok(())).is_err());
    assert!(near(root, &path, 1., 1., || Ok(false), |_, _| panic!()).is_err());
    assert!(scan(root, &path, 1, || Ok(false), |_, _| panic!()).is_err());
    assert_eq!(
        scan(root, &path, 1, || Ok(true), |_, _| err("已停止"))
            .unwrap_err()
            .1,
        "已停止"
    );
    // Stop a running decoder while the reader is blocked waiting for data.
    {
        let work = Work::new(root, &path)?;
        let mut cmd = work.decoder(false)?;
        cmd.args(["-re", "-i", "fd:", "-f", "rawvideo", "pipe:1"]);
        let active = std::cell::Cell::new(true);
        let outcome = process::run_while(&mut cmd, 8, 65536, "解码失败", || {
            Ok(active.replace(false))
        });
        assert_eq!(outcome.unwrap_err().1, "索引任务已变更");
    }
    let short = root.join("objects/short");
    generate(&short, "color=c=red:size=64x36:rate=25:duration=0.04")?;
    let mut times = Vec::new();
    scan(
        root,
        &short,
        5,
        || Ok(true),
        |time, rgb| {
            color(time, rgb);
            times.push(time);
            Ok(())
        },
    )?;
    assert_eq!(times, [0.]);

    // A held frame should match throughout a gap in presentation times.
    let sparse = root.join("objects/sparse");
    generate(
        &sparse,
        concat!(
            "color=c=red:size=64x36:rate=25:duration=0.16,",
            "drawbox=color=lime:t=fill:enable='eq(n,1)',",
            "drawbox=color=blue:t=fill:enable='eq(n,2)',",
            "drawbox=color=white:t=fill:enable='eq(n,3)',",
            "setpts='if(eq(N,0),0,if(eq(N,1),25,if(eq(N,2),250,500)))'"
        ),
    )?;
    let check_gap = |time: f64, rgb: &[u8]| {
        let channel = if time < 1. {
            0
        } else if time < 10. {
            1
        } else {
            2
        };
        assert!(rgb[channel] > 220, "wrong held frame at {time}");
        assert_eq!(rgb[0] > 220 && rgb[1] > 220, time >= 20.);
        Ok(())
    };
    scan(root, &sparse, 1, || Ok(true), check_gap)?;
    near(root, &sparse, 10., 2., || Ok(true), check_gap)?;
    near(root, &sparse, 20., 2., || Ok(true), check_gap)?;
    keyframes(root, &sparse, &[0.8, 9.8, 10., 19.8, 20.], |t, path| {
        check_gap(t, image::open(path).unwrap().to_rgb8().as_raw())
    })?;
    assert_eq!(fs::read_dir(root.join("maintenance"))?.count(), 0);
    Ok(())
}

#[test]
fn analysis_directories_are_private_and_cleaned_independently() -> Result<()> {
    let app = Instance::new(".work/tmp");
    let path = app.0.join("objects/test");
    fs::write(&path, b"video")?;
    let first = Work::new(&app.0, &path)?;
    let second = Work::new(&app.0, &path)?;
    assert_ne!(first.dir, second.dir);
    assert_eq!(
        first.dir.parent(),
        Some(app.0.join("maintenance").as_path())
    );
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        assert_eq!(first.dir.metadata()?.permissions().mode() & 0o077, 0);
    }
    let dir = first.dir.clone();
    drop(first);
    assert!(!dir.exists() && second.dir.is_dir());
    Ok(())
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
    let app = Instance::media();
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

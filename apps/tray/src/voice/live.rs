//! Explicit, opt-in cloud acceptance checks. Normal tests never contact speech providers.
use super::*;

const PHRASE: &str = "大家好，我先说一下我的看法。";

fn save(engine: &str, bytes: &[u8]) -> Result<(), String> {
    if bytes.is_empty() {
        return Err(format!("{engine} did not return audio"));
    }
    let directory = std::env::var_os("AGENTNAVE_VOICE_LIVE_DIR")
        .map(PathBuf::from)
        .unwrap_or_else(|| Path::new(env!("CARGO_MANIFEST_DIR")).join("target/voice-live"));
    std::fs::create_dir_all(&directory).map_err(|error| error.to_string())?;
    let path = directory.join(format!("{engine}.mp3"));
    std::fs::write(&path, bytes).map_err(|error| error.to_string())?;
    eprintln!("{engine}: {} ({} bytes)", path.display(), bytes.len());
    Ok(())
}

#[test]
#[ignore = "Live ElevenLabs synthesis consumes quota and requires explicit authorization"]
fn elevenlabs_live() -> Result<(), String> {
    let Ok(key) = std::env::var("ELEVENLABS_API_KEY") else {
        eprintln!("ElevenLabs: skipped (ELEVENLABS_API_KEY is not set)");
        return Ok(());
    };
    if key.trim().is_empty() {
        eprintln!("ElevenLabs: skipped (ELEVENLABS_API_KEY is empty)");
        return Ok(());
    }
    let voices = elevenlabs::voices(&key)?;
    eprintln!("ElevenLabs: {} voices", voices.len());
    let voice = voices
        .first()
        .ok_or("ElevenLabs did not return any available voices")?;
    let audio = elevenlabs::synthesize(&key, elevenlabs::DEFAULT_MODEL, &voice.id, PHRASE)?;
    save("elevenlabs", &audio)
}

#[test]
#[ignore = "Live MiniMax synthesis consumes quota and requires explicit authorization"]
fn minimax_live() -> Result<(), String> {
    let Ok(key) = std::env::var("MINIMAX_API_KEY") else {
        eprintln!("MiniMax: skipped (MINIMAX_API_KEY is not set)");
        return Ok(());
    };
    if key.trim().is_empty() {
        eprintln!("MiniMax: skipped (MINIMAX_API_KEY is empty)");
        return Ok(());
    }
    let region = std::env::var("MINIMAX_REGION").unwrap_or_else(|_| "cn".into());
    if !matches!(region.as_str(), "cn" | "global") {
        return Err("MINIMAX_REGION must be cn or global".into());
    }
    let voices = minimax::voices(&key, &region)?;
    eprintln!("MiniMax: {} voices ({region})", voices.len());
    let voice = voices
        .first()
        .ok_or("MiniMax did not return any available voices")?;
    let audio = minimax::synthesize(&key, minimax::DEFAULT_MODEL, &voice.id, PHRASE, &region)?;
    save("minimax", &audio)
}

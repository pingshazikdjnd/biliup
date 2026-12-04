use crate::downloader::error::Result;
use crate::downloader::util::{LifecycleFile, Segmentable};
use m3u8_rs::Playlist;

use std::fs::File;
use std::io::{BufWriter, Write};
use std::time::Duration;
use tracing::{debug, info, warn};
use url::Url;

use crate::client::StatelessClient;

pub async fn download(
    url: &str,
    client: &StatelessClient,
    file: LifecycleFile,
    mut splitting: Segmentable,
) -> Result<()> {
    info!("Downloading {}...", url);
    let resp = client.retryable(url).await?;
    info!("{}", resp.status());
    // let mut resp = resp.bytes_stream();
    let bytes = resp.bytes().await?;
    let mut ts_file = TsFile::new(file)?;

    let mut media_url = Url::parse(url)?;
    let mut pl = match m3u8_rs::parse_playlist(&bytes) {
        Ok((_i, Playlist::MasterPlaylist(pl))) => {
            info!("Master playlist:\n{:#?}", pl);
            let variant = pl.variants.first().ok_or_else(|| {
                crate::downloader::error::Error::Custom("Empty HLS master playlist".to_string())
            })?;
            media_url = media_url.join(&variant.uri)?;
            info!("media url: {media_url}");
            let resp = client.retryable(media_url.as_str()).await?;
            let bs = resp.bytes().await?;
            match m3u8_rs::parse_media_playlist(&bs) {
                Ok((_, pl)) => pl,
                Err(e) => {
                    return Err(crate::downloader::error::Error::Custom(format!(
                        "Unable to parse HLS media playlist: {e}"
                    )));
                }
            }
        }
        Ok((_i, Playlist::MediaPlaylist(pl))) => {
            info!("Media playlist:\n{:#?}", pl);
            info!("index {}", pl.media_sequence);
            pl
        }
        Err(e) => {
            return Err(crate::downloader::error::Error::Custom(format!(
                "HLS playlist parsing error: {e}"
            )));
        }
    };
    let mut previous_last_segment = 0;
    let mut stale_polls: u32 = 0;
    let mut parse_errors: u32 = 0;
    loop {
        if pl.segments.is_empty() {
            info!("Segments array is empty - stream finished");
            break;
        }
        let mut seq = pl.media_sequence;
        let mut downloaded_any = false;
        for segment in &pl.segments {
            if seq > previous_last_segment {
                if (previous_last_segment > 0) && (seq > (previous_last_segment + 1)) {
                    warn!("SEGMENT INFO SKIPPED");
                }
                debug!("Yield segment");
                if segment.discontinuity {
                    warn!("#EXT-X-DISCONTINUITY");
                    ts_file.create_new()?;
                    splitting.reset();
                }
                let length = download_to_file(
                    media_url.join(&segment.uri)?,
                    client,
                    ts_file.writer_mut()?,
                )
                .await?;
                splitting.increase_size(length);
                splitting.increase_time(Duration::from_secs(segment.duration.max(0.0) as u64));
                if splitting.needed() {
                    ts_file.create_new()?;
                    splitting.reset();
                }
                previous_last_segment = seq;
                downloaded_any = true;
            }
            seq += 1;
        }
        if pl.end_list {
            info!("HLS playlist reached EXT-X-ENDLIST - stream finished");
            break;
        }
        let poll_interval = Duration::from_secs((pl.target_duration / 2).clamp(1, 5));
        if downloaded_any {
            stale_polls = 0;
        } else {
            stale_polls += 1;
            if stale_polls >= 30 {
                warn!("HLS playlist stalled without new segments for {stale_polls} polls, stopping");
                break;
            }
            tokio::time::sleep(poll_interval).await;
        }
        let resp = client.retryable(media_url.as_str()).await?;
        let bs = resp.bytes().await?;
        match m3u8_rs::parse_media_playlist(&bs) {
            Ok((_, playlist)) => {
                parse_errors = 0;
                pl = playlist;
            }
            Err(e) => {
                parse_errors += 1;
                warn!("Failed to parse refreshed HLS playlist ({parse_errors}/5): {e}");
                if parse_errors >= 5 {
                    return Err(crate::downloader::error::Error::Custom(format!(
                        "Repeated HLS playlist parse errors: {e}"
                    )));
                }
                tokio::time::sleep(poll_interval).await;
            }
        }
    }
    info!("Done...");
    Ok(())
}

async fn download_to_file(url: Url, client: &StatelessClient, out: &mut impl Write) -> Result<u64> {
    debug!("url: {url}");
    let mut response = client.retryable(url.as_str()).await?;
    let mut length: u64 = 0;
    while let Some(chunk) = response.chunk().await? {
        length += chunk.len() as u64;
        out.write_all(&chunk)?;
    }
    // let mut out = File::options()
    //     .append(true)
    //     .open(format!("{file_name}.ts"))?;
    // let length = response.copy_to(out)?;
    Ok(length)
}

pub struct TsFile {
    pub buf_writer: Option<BufWriter<File>>,
    pub file: LifecycleFile,
}

impl TsFile {
    pub fn new(mut file: LifecycleFile) -> std::io::Result<Self> {
        let path = file.create()?;
        Ok(Self {
            buf_writer: Some(Self::create(path)?),
            file,
        })
    }

    fn flush_and_close(&mut self) -> bool {
        if let Some(mut writer) = self.buf_writer.take() {
            let _ = writer.flush();
            drop(writer);
            true
        } else {
            false
        }
    }

    pub fn writer_mut(&mut self) -> std::io::Result<&mut BufWriter<File>> {
        self.buf_writer.as_mut().ok_or_else(|| {
            std::io::Error::new(std::io::ErrorKind::BrokenPipe, "TsFile writer is closed")
        })
    }

    pub fn create_new(&mut self) -> std::io::Result<()> {
        if self.flush_and_close() {
            self.file.rename();
        }
        let path = self.file.create()?;
        self.buf_writer = Some(Self::create(path)?);
        Ok(())
    }

    fn create<P: AsRef<std::path::Path>>(path: P) -> std::io::Result<BufWriter<File>> {
        let path = path.as_ref();
        let out = match File::create(path) {
            Ok(o) => o,
            Err(e) => {
                return Err(std::io::Error::new(
                    e.kind(),
                    format!("Unable to create file {}", path.display()),
                ));
            }
        };
        info!("create file {}", path.display());
        Ok(BufWriter::new(out))
    }
}

impl Drop for TsFile {
    fn drop(&mut self) {
        if self.flush_and_close() {
            self.file.rename()
        }
    }
}

#[cfg(test)]
mod tests {
    use anyhow::Result;
    use reqwest::Url;

    #[test]
    fn test_url() -> Result<()> {
        let url = Url::parse("h://host.path/to/remote/resource.m3u8")?;
        let scheme = url.scheme();
        let new_url = url.join("http://path.host/remote/resource.ts")?;
        println!("{url}, {scheme}");
        println!("{new_url}, {scheme}");
        Ok(())
    }

    #[test]
    fn it_works() -> Result<()> {
        // download(
        //     "test.ts")?;
        Ok(())
    }
}

use crate::downloader::flv_parser::{
    AACPacketType, AVCPacketType, CodecId, FrameType, ScriptData, SoundFormat, SoundRate,
    SoundSize, SoundType, TagHeader,
};

use crate::downloader::util::LifecycleFile;
use byteorder::{BigEndian, WriteBytesExt};
use serde::Serialize;
use std::fs::File;
use std::io::{BufWriter, Write};

use tracing::{error, info};

const FLV_HEADER: [u8; 9] = [
    0x46, // 'F'
    0x4c, //'L'
    0x56, //'V'
    0x01, //version
    0x05, //00000101  audio tag  and video tag
    0x00, 0x00, 0x00, 0x09, //flv header size
]; // 9

pub struct FlvFile {
    pub buf_writer: Option<BufWriter<File>>,
    pub file: LifecycleFile,
}

impl FlvFile {
    pub fn new(mut file: LifecycleFile) -> std::io::Result<Self> {
        // let file_name = util::format_filename(file_name);
        let path = file.create()?;
        Ok(Self {
            buf_writer: Some(Self::create(path)?),
            file,
        })
    }

    fn flush_and_close(&mut self) -> std::io::Result<bool> {
        if let Some(mut writer) = self.buf_writer.take() {
            let flush_res = writer.flush();
            drop(writer);
            flush_res.map(|()| true)
        } else {
            Ok(false)
        }
    }

    fn writer_mut(&mut self) -> std::io::Result<&mut BufWriter<File>> {
        self.buf_writer.as_mut().ok_or_else(|| {
            std::io::Error::new(std::io::ErrorKind::BrokenPipe, "FlvFile writer is closed")
        })
    }

    pub fn create_new(&mut self) -> std::io::Result<()> {
        if self.flush_and_close()? {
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
                    format!("Unable to create flv file {}", path.display()),
                ));
            }
        };
        info!("create flv file {}", path.display());
        let mut buf_writer = BufWriter::new(out);
        buf_writer.write_all(&FLV_HEADER)?;
        Self::write_previous_tag_size(&mut buf_writer, 0)?;
        Ok(buf_writer)
    }

    pub fn write_tag(
        &mut self,
        tag_header: &TagHeader,
        body: &[u8],
        previous_tag_size: &[u8],
    ) -> std::io::Result<usize> {
        self.write_tag_header(tag_header)?;
        let writer = self.writer_mut()?;
        writer.write_all(body)?;
        writer.write_all(previous_tag_size)?;
        Ok(previous_tag_size.len())
    }

    pub fn write_tag_header(&mut self, tag_header: &TagHeader) -> std::io::Result<()> {
        let writer = self.writer_mut()?;
        writer.write_u8(tag_header.tag_type as u8)?;
        writer.write_u24::<BigEndian>(tag_header.data_size)?;
        writer.write_u24::<BigEndian>(tag_header.timestamp & 0xffffff)?;
        let timestamp_ext = ((tag_header.timestamp >> 24) & 0xff) as u8;
        writer.write_u8(timestamp_ext)?;
        writer.write_u24::<BigEndian>(tag_header.stream_id)
    }

    pub fn write_previous_tag_size(
        writer: &mut impl Write,
        previous_tag_size: u32,
    ) -> std::io::Result<usize> {
        writer.write(&previous_tag_size.to_be_bytes())
    }
}

impl Drop for FlvFile {
    fn drop(&mut self) {
        match self.flush_and_close() {
            Ok(true) => self.file.rename(),
            Ok(false) => {}
            Err(err) => {
                error!("Failed to flush FLV file before finalizing: {err}");
            }
        }
    }
}

#[derive(Debug, PartialEq, Serialize)]
pub struct FlvTag<'a> {
    pub header: TagHeader,
    pub data: TagDataHeader<'a>,
}

pub fn to_json<T: ?Sized + Serialize>(mut writer: impl Write, t: &T) -> std::io::Result<usize> {
    serde_json::to_writer(&mut writer, t)?;
    writer.write("\n".as_ref())
}

#[derive(Debug, PartialEq, Serialize)]
pub enum TagDataHeader<'a> {
    Audio {
        sound_format: SoundFormat,
        sound_rate: SoundRate,
        sound_size: SoundSize,
        sound_type: SoundType,
        packet_type: Option<AACPacketType>,
    },
    Video {
        frame_type: FrameType,
        codec_id: CodecId,
        packet_type: Option<AVCPacketType>,
        composition_time: Option<i32>,
    },
    Script(ScriptData<'a>),
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::downloader::flv_parser::TagType;
    use std::sync::{Arc, Mutex};

    #[test]
    fn test_flv_file_flushes_and_closes_before_rename_hook() -> std::io::Result<()> {
        let dir = std::env::temp_dir().join(format!("biliup_flv_flush_{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir)?;

        let observed_sizes: Arc<Mutex<Vec<u64>>> = Arc::new(Mutex::new(Vec::new()));
        let observed_clone = Arc::clone(&observed_sizes);
        let template = dir.join("seg").to_string_lossy().to_string();
        let lf = LifecycleFile::new(
            &template,
            "flv",
            Some(Box::new(move |final_path| {
                let len = std::fs::metadata(final_path).map(|m| m.len()).unwrap_or(0);
                observed_clone.lock().unwrap().push(len);
            })),
        );

        let tag = TagHeader {
            tag_type: TagType::Video,
            data_size: 4,
            timestamp: 100,
            stream_id: 0,
        };
        {
            let mut flv = FlvFile::new(lf)?;
            flv.write_tag(&tag, b"ABCD", &[0, 0, 0, 15])?;
            flv.create_new()?;
            flv.write_tag(&tag, b"EFGH", &[0, 0, 0, 15])?;
        }

        let sizes = observed_sizes.lock().unwrap().clone();
        // 9B header + 4B prev_tag_size + (11B tag header + 4B body + 4B prev_tag_size) = 32B
        assert_eq!(sizes, vec![32, 32]);
        let _ = std::fs::remove_dir_all(&dir);
        Ok(())
    }
}

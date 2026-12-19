//! The same small RGB raster is used for uploaded images, queries and video.
//! Eight bytes describe the light/dark layout. A 4×4 grid of 12-bit colours
//! disambiguates low-contrast frames and equal layouts with different hues.
use crate::core::{err, Result};
use image::{DynamicImage, ImageDecoder, ImageReader};
use std::io::{BufRead, Seek};

pub(super) fn decode<R: BufRead + Seek>(input: R, max_pixels: u64) -> Result<DynamicImage> {
    let mut reader = ImageReader::new(input).with_guessed_format()?;
    let mut limits = image::Limits::default();
    limits.max_image_width = Some(16_384);
    limits.max_image_height = Some(16_384);
    limits.max_alloc = Some(max_pixels * 8);
    reader.limits(limits);
    let Ok(mut decoder) = reader.into_decoder() else {
        return err("图片格式不支持或超出尺寸限制，请使用 JPEG、PNG、WebP、GIF 或 BMP");
    };
    let (w, h) = decoder.dimensions();
    if !(1..=max_pixels).contains(&(u64::from(w) * u64::from(h)))
        || decoder.total_bytes() > max_pixels * 4
    {
        return err("图片尺寸超出视觉分析上限，请缩小后再试");
    }
    let orientation = decoder.orientation().ok();
    let Ok(mut image) = DynamicImage::from_decoder(decoder) else {
        return err("图片解码失败，请检查图片是否完整");
    };
    if let Some(o) = orientation {
        image.apply_orientation(o);
    }
    Ok(image)
}

pub(super) fn pixels(image: &DynamicImage, size: u32) -> Vec<u8> {
    let raster = image
        .resize_exact(size, size, image::imageops::FilterType::Triangle)
        .into_rgba8();
    let mut data = Vec::with_capacity((size * size * 3) as usize);
    for pixel in raster.pixels() {
        for &channel in &pixel.0[..3] {
            data.push(255 - ((255 - u16::from(channel)) * u16::from(pixel[3]) / 255) as u8);
        }
    }
    data
}

pub(super) const SIZE: usize = 32;
#[derive(Clone, Copy, Debug)]
pub(super) struct Signature(pub [u8; SIZE]);

impl Signature {
    pub fn from_rgb(rgb: &[u8]) -> Result<Self> {
        if rgb.len() != 32 * 32 * 3 {
            return err("视觉采样尺寸异常");
        }
        let mut light = [0u32; 64];
        let mut colours = [0u32; 48];
        for (i, p) in rgb.as_chunks::<3>().0.iter().enumerate() {
            let (x, y) = (i % 32, i / 32);
            light[y / 4 * 8 + x / 4] += u32::from(p[0]) + 2 * u32::from(p[1]) + u32::from(p[2]);
            for k in 0..3 {
                colours[(y / 8 * 4 + x / 8) * 3 + k] += u32::from(p[k]);
            }
        }
        let mean = light.iter().sum::<u32>() / 64;
        let mut packed = [0; SIZE];
        for (i, luma) in light.into_iter().enumerate() {
            // A small dead band avoids encoding compression noise on flat areas.
            packed[i / 8] |= u8::from(luma > mean + 3 * 64) << (i % 8);
        }
        for (i, c) in colours.into_iter().enumerate() {
            let value = ((c + 8 * 64) / (17 * 64)) as u8;
            packed[8 + i / 2] |= value << ((i % 2) * 4);
        }
        Ok(Self(packed))
    }

    pub fn score(&self, other: &Self) -> f64 {
        let mut bits = 0;
        let mut squared = 0;
        for (i, (&a, &b)) in self.0.iter().zip(&other.0).enumerate() {
            if i < 8 {
                bits += (a ^ b).count_ones();
            } else {
                squared += i32::from((a >> 4).abs_diff(b >> 4)).pow(2)
                    + i32::from((a & 15).abs_diff(b & 15)).pow(2);
            }
        }
        let colour = (f64::from(squared) / 48.).sqrt() / 15.;
        (1. - 1.8 * colour - 0.68 * f64::from(bits) / 64.).max(0.)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn compression_noise_is_closer_than_inverted_layout_or_flat_colour() {
        let pattern = |flipped: bool, loss: u8| {
            let mut pixels = Vec::new();
            for x in 0..1024 {
                let v = if (x % 32 < 16) ^ flipped { 224 } else { 32 };
                pixels.extend([v - loss, v - loss, 28]);
            }
            Signature::from_rgb(&pixels).unwrap()
        };
        let a = pattern(false, 0);
        assert_eq!(a.score(&a), 1.);
        assert!(a.score(&pattern(false, 8)) > 0.84);
        assert!(a.score(&pattern(true, 0)) < 0.58);
        assert!(a.score(&Signature::from_rgb(&[128; 3072]).unwrap()) < 0.58);
        let red = Signature::from_rgb(&[255, 0, 0].repeat(1024)).unwrap();
        let blue = Signature::from_rgb(&[0, 0, 255].repeat(1024)).unwrap();
        assert!(red.score(&blue) < 0.58);
        assert!(Signature::from_rgb(&[]).is_err());
    }
}

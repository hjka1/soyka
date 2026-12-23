//! Word times of a segment (from context.rs of whisper-rs).

use crate::vocab::Vocab;
use crate::{FullSegment, Whisper, Word};

impl Whisper {
    /// The segment's words with their times in centiseconds.
    pub fn words(&self, segment: &FullSegment) -> Vec<Word> {
        let spaceless = Whisper::lang_str(self.lang_id()).is_some_and(|l| ["zh", "ja", "th", "lo", "my", "yue"].contains(&l));
        words(segment, &self.model.vocab, spaceless)
    }
}

/// Groups a segment's text tokens into words: a token whose bytes open with a
/// space starts a new word, and in a language without spaces every token does. Bytes are joined before decoding, since a BPE token
/// can hold half of a multi-byte character. Empty unless every text token has
/// a timestamp, which `token_timestamps` computes.
fn words(segment: &FullSegment, vocab: &Vocab, spaceless: bool) -> Vec<Word> {
    let tokens = segment
        .tokens
        .iter()
        .filter(|token| token.id < vocab.token_eot)
        .collect::<Vec<_>>();
    if tokens.is_empty() || tokens.iter().any(|token| token.t0 < 0 || token.t1 < 0) {
        return Vec::new();
    }
    let mut words = Vec::new();
    let mut bytes = Vec::new();
    let (mut start, mut end) = (tokens[0].t0, tokens[0].t1);
    for token in tokens {
        let piece = vocab.token_bytes(token.id);
        let opens = piece.first() == Some(&b' ') || spaceless && std::str::from_utf8(&bytes).is_ok();
        if opens && !bytes.is_empty() {
            words.push(Word {
                start,
                end,
                text: String::from_utf8_lossy(&bytes).into_owned(),
            });
            bytes.clear();
            start = token.t0;
        }
        bytes.extend_from_slice(piece);
        end = token.t1.max(start);
    }
    if !bytes.is_empty() {
        words.push(Word {
            start,
            end,
            text: String::from_utf8_lossy(&bytes).into_owned(),
        });
    }
    words
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::TokenData;

    #[test]
    fn words_open_on_a_space_and_without_spaces_on_every_whole_character() {
        let said = |pieces: &[&[u8]], spaceless| {
            let vocab = Vocab::new(pieces.iter().map(|p| p.to_vec()).collect(), 51865);
            let token = |i: usize| TokenData { id: i as i32, t0: i as i64, t1: i as i64 + 1, ..TokenData::empty() };
            let segment = FullSegment { tokens: (0..pieces.len()).map(token).collect(), ..Default::default() };
            words(&segment, &vocab, spaceless).into_iter().map(|w| (w.text, w.start, w.end)).collect::<Vec<_>>()
        };
        assert_eq!(said(&[b" on", b"e", b" two"], false), [(" one".into(), 0, 2), (" two".into(), 2, 3)]);
        // the second character is split between two tokens
        let (a, b) = "\u{65E5}\u{672C}".as_bytes().split_at(4);
        assert_eq!(said(&[&a[..3], &a[3..], b], true), [("\u{65E5}".into(), 0, 1), ("\u{672C}".into(), 1, 3)]);
    }
}

//! Словарь многоязычного Whisper: жетоны текста, служебные и отметки времени.

/// Языки в порядке их жетонов. Последнего, кантонского, нет у small и medium.
const LANGS: [&str; 100] = [
    "en", "zh", "de", "es", "ru", "ko", "fr", "ja", "pt", "tr", "pl", "ca", "nl", "ar", "sv", "it", "id", "hi", "fi", "vi",
    "he", "uk", "el", "ms", "cs", "ro", "da", "hu", "ta", "no", "th", "ur", "hr", "bg", "lt", "la", "mi", "ml", "cy", "sk",
    "te", "fa", "lv", "bn", "sr", "az", "sl", "kn", "et", "mk", "br", "eu", "is", "hy", "ne", "mn", "bs", "kk", "sq", "sw",
    "gl", "mr", "pa", "si", "km", "sn", "yo", "so", "af", "oc", "ka", "be", "tg", "sd", "gu", "am", "yi", "lo", "uz", "fo",
    "ht", "ps", "tk", "nn", "mt", "sa", "lb", "my", "bo", "tl", "mg", "as", "tt", "haw", "ln", "ha", "ba", "jw", "su", "yue",
];

/// Знаки, которых не бывает в речи: скобки, ноты, кавычки, тире в начале слова. Список OpenAI, у всех размеров один.
const NOT_SPEECH: [u32; 82] = [
    1, 2, 7, 8, 9, 10, 14, 25, 26, 27, 28, 29, 31, 58, 59, 60, 61, 62, 63, 90, 91, 92, 93, 359, 503, 522, 542, 873, 893, 902,
    918, 922, 931, 1350, 1853, 1982, 2460, 2627, 3246, 3253, 3268, 3536, 3846, 3961, 4183, 4667, 6585, 6647, 7273, 9061, 9383,
    10428, 10929, 11938, 12033, 12331, 12562, 13793, 14157, 14635, 15265, 15618, 16553, 16604, 18362, 18956, 20075, 21675,
    22520, 26130, 26161, 26435, 28279, 29464, 31650, 32302, 32470, 36865, 42863, 47425, 49870, 50254,
];

pub const END: u32 = 50257;
pub const START: u32 = 50258;
const SPACE: u32 = 220;

pub struct Vocab {
    pieces: Vec<Vec<u8>>,
    pub size: usize,
    langs: u32,
}

impl Vocab {
    /// size – строк у таблицы слов модели, по нему видно, сколько в ней языков.
    pub fn new(pieces: Vec<Vec<u8>>, size: usize) -> Self {
        Self { pieces, size, langs: (size - 51766).min(LANGS.len()) as u32 }
    }

    pub fn lang(&self, code: &str) -> Option<u32> {
        LANGS[..self.langs as usize].iter().position(|&l| l == code).map(|i| START + 1 + i as u32)
    }

    /// Язык с лучшей оценкой в ответе на один жетон START.
    pub fn best_lang(&self, logits: &[f32]) -> &'static str {
        let of = |i: &usize| logits[START as usize + 1 + i];
        LANGS[(0..self.langs as usize).max_by(|a, b| of(a).total_cmp(&of(b))).unwrap()]
    }

    pub fn transcribe(&self) -> u32 {
        START + self.langs + 2 // между ними – «перевести»
    }

    /// «Речи нет».
    pub fn silence(&self) -> u32 {
        self.no_times() - 1
    }

    pub fn no_times(&self) -> u32 {
        self.zero() - 1
    }

    /// Отметка времени 0:00; каждая следующая – на 0,02 с позже.
    pub fn zero(&self) -> u32 {
        START + self.langs + 7
    }

    pub fn is_text(&self, token: u32) -> bool {
        token < END
    }

    pub fn is_time(&self, token: u32) -> bool {
        token >= self.zero()
    }

    pub fn bytes(&self, token: u32) -> &[u8] {
        if self.is_text(token) { self.pieces.get(token as usize).map_or(&[], |p| p) } else { &[] }
    }

    pub fn text(&self, tokens: &[u32]) -> String {
        let all: Vec<u8> = tokens.iter().flat_map(|&t| self.bytes(t)).copied().collect();
        String::from_utf8_lossy(&all).into_owned()
    }

    /// Слово в этом языке – каждый знак: пробелов между словами нет.
    pub fn spaceless(lang: &str) -> bool {
        ["zh", "ja", "th", "lo", "my", "yue"].contains(&lang)
    }

    /// Что модели запрещено всегда; первым – ещё и пробел с концом ответа.
    pub fn banned(&self, first: bool) -> impl Iterator<Item = u32> + '_ {
        NOT_SPEECH.into_iter().chain(START..self.zero()).chain([SPACE, END].into_iter().filter(move |_| first))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn special_tokens_stand_where_openai_put_them() {
        let old = Vocab::new(vec![], 51865);
        assert_eq!((old.lang("en"), old.lang("ru"), old.lang("yue")), (Some(50259), Some(50263), None));
        assert_eq!((old.transcribe(), old.silence(), old.no_times(), old.zero()), (50359, 50362, 50363, 50364));
        let v3 = Vocab::new(vec![], 51866);
        assert_eq!((v3.lang("yue"), v3.transcribe(), v3.zero()), (Some(50358), 50360, 50365));
        // 1500 отметок от 0:00 до 0:30 – до конца таблицы
        assert_eq!((old.zero() + 1501, v3.zero() + 1501), (51865, 51866));
    }

    #[test]
    fn half_a_letter_is_joined_before_reading() {
        let v = Vocab::new(vec![b" \xD0".to_vec(), b"\xB4".to_vec()], 51865);
        assert_eq!(v.text(&[0, 1, END, v.zero() + 3]), " д");
    }
}

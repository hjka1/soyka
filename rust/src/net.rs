//! Доступ в интернет для скачивания моделей и обновлений: через прокси и с сертификатами Windows – как у браузера. Без этого в офисной
//! сети, где весь трафик идёт через прокси со своим сертификатом, ни одна модель не скачалась бы.
use std::time::Duration;

use anyhow::Result;

pub fn agent(url: &str) -> Result<ureq::Agent> {
    let wait = Duration::from_secs(30);
    let mut b = ureq::AgentBuilder::new().timeout_connect(wait).timeout_read(wait).user_agent("soyka");
    #[cfg(windows)] // проверяет сертификаты сама Windows: в её хранилище есть и сертификат компании
    {
        b = b.tls_connector(std::sync::Arc::new(native_tls::TlsConnector::new()?));
    }
    if let Some(p) = proxy(url) {
        b = b.proxy(p);
    }
    Ok(b.build())
}

/// Почему не скачалось – словами, без адресов. Остальные ошибки – как есть.
pub fn why(e: &anyhow::Error) -> String {
    match e.downcast_ref() {
        Some(ureq::Error::Transport(t)) if t.kind() == ureq::ErrorKind::Dns => "нет подключения к интернету".into(),
        Some(ureq::Error::Transport(_)) => "сервер не отвечает".into(),
        _ => format!("{e}"),
    }
}

/// Прокси для адреса: из переменных среды, а если их нет – из настроек Windows. None – напрямую.
fn proxy(url: &str) -> Option<ureq::Proxy> {
    if ["://127.0.0.1", "://localhost"].iter().any(|h| url.contains(h)) {
        return None;
    }
    let env = ["HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"].iter().find_map(|k| usable(&std::env::var(k).ok()?));
    env.or_else(|| usable(&of_windows(url)?))
}

/// Какой прокси программа не умеет (SOCKS, соединение с самим прокси по https), того будто нет: раньше качалось и без него.
fn usable(address: &str) -> Option<ureq::Proxy> {
    let a = address.trim();
    if a.is_empty() || a.to_lowercase().starts_with("socks") { None } else { ureq::Proxy::new(a).ok() }
}

/// Строка настроек Windows: «proxy:8080» или «http=proxy:8080;https=proxy:8443». -> прокси для https.
fn pick(list: &str) -> Option<String> {
    let all: Vec<&str> = list.split([';', ' ']).map(str::trim).filter(|s| !s.is_empty()).collect();
    let named = |k: &str| all.iter().find_map(|p| p.to_lowercase().starts_with(k).then(|| &p[k.len()..]));
    named("https=").or_else(|| named("http=")).or_else(|| all.iter().copied().find(|p| !p.contains('='))).map(String::from)
}

#[cfg(not(windows))]
fn of_windows(_: &str) -> Option<String> {
    None
}

/// Настройки «Прокси-сервер» Windows: сценарий (PAC), автоопределение или адрес.
#[cfg(windows)]
fn of_windows(url: &str) -> Option<String> {
    use windows_sys::Win32::Foundation::GlobalFree;
    use windows_sys::Win32::Networking::WinHttp::*;

    /// Забрать строку, выделенную WinHTTP.
    unsafe fn take(p: *mut u16) -> Option<String> {
        if p.is_null() {
            return None;
        }
        let n = (0..).take_while(|&i| *p.add(i) != 0).count();
        let s = String::from_utf16_lossy(std::slice::from_raw_parts(p, n));
        GlobalFree(p.cast());
        Some(s).filter(|s| !s.trim().is_empty())
    }
    let wide = |s: &str| s.encode_utf16().chain([0]).collect::<Vec<u16>>();
    // SAFETY: структуры – нулевые, как WinHTTP и просит; строки, что она вернула, освобождает take; дескриптор закрывается
    unsafe {
        let mut c: WINHTTP_CURRENT_USER_IE_PROXY_CONFIG = std::mem::zeroed();
        if WinHttpGetIEProxyConfigForCurrentUser(&mut c) == 0 {
            return None;
        }
        let (script, fixed, _) = (take(c.lpszAutoConfigUrl), take(c.lpszProxy), take(c.lpszProxyBypass));
        if script.is_some() || c.fAutoDetect != 0 {
            let session = WinHttpOpen(std::ptr::null(), WINHTTP_ACCESS_TYPE_NO_PROXY, std::ptr::null(), std::ptr::null(), 0);
            let (url, script) = (wide(url), script.map(|s| wide(&s)));
            let mut how: WINHTTP_AUTOPROXY_OPTIONS = std::mem::zeroed();
            how.fAutoLogonIfChallenged = 1;
            match &script {
                Some(s) => (how.dwFlags, how.lpszAutoConfigUrl) = (WINHTTP_AUTOPROXY_CONFIG_URL, s.as_ptr()),
                None => (how.dwFlags, how.dwAutoDetectFlags) = (WINHTTP_AUTOPROXY_AUTO_DETECT, WINHTTP_AUTO_DETECT_TYPE_DHCP | WINHTTP_AUTO_DETECT_TYPE_DNS_A),
            }
            let mut got: WINHTTP_PROXY_INFO = std::mem::zeroed();
            let ok = !session.is_null() && WinHttpGetProxyForUrl(session, url.as_ptr(), &mut how, &mut got) != 0;
            if !session.is_null() {
                WinHttpCloseHandle(session);
            }
            if ok {
                let (list, _) = (take(got.lpszProxy), take(got.lpszProxyBypass));
                return list.and_then(|l| pick(&l)); // сценарий ответил «напрямую» – значит, напрямую
            }
        }
        fixed.and_then(|l| pick(&l))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_failure_is_said_in_words() {
        let said = |url: &str| why(&ureq::get(url).call().unwrap_err().into());
        assert_eq!(said("http://soyka.invalid/"), "нет подключения к интернету");
        assert_eq!(said("http://127.0.0.1:1/"), "сервер не отвечает");
        assert_eq!(why(&anyhow::anyhow!("связь прервалась")), "связь прервалась");
    }

    #[test]
    fn the_proxy_for_https_is_picked_from_windows_settings() {
        assert_eq!(pick("proxy.local:8080").as_deref(), Some("proxy.local:8080"));
        assert_eq!(pick("http=a:80;https=b:443;socks=c:1").as_deref(), Some("b:443"));
        assert_eq!(pick("HTTP=a:80").as_deref(), Some("a:80"));
        assert_eq!(pick("a:80; b:81").as_deref(), Some("a:80"));
        assert_eq!((pick(""), pick("socks=c:1")), (None, None));
        assert!(proxy("http://127.0.0.1:9/ф").is_none());
        let known = |a: &str| usable(a).is_some();
        assert!(known("proxy.local:8080") && known("http://user:pass@proxy.local:8080"));
        assert!(!known("socks5://127.0.0.1:10808") && !known("https://proxy:8443") && !known(" "));
        assert!(agent("https://huggingface.co/x").is_ok()); // и настройки этого компьютера не ломают
    }
}

//! Сколько потоков давать распознаванию и закрепление за быстрыми ядрами.

/// [(класс производительности ядра, [(группа, маска потоков)])]
#[cfg(windows)]
fn cores() -> Vec<(u8, Vec<(u16, usize)>)> {
    use windows_sys::Win32::System::SystemInformation::*;
    let mut len = 0u32;
    unsafe { GetLogicalProcessorInformationEx(RelationProcessorCore, std::ptr::null_mut(), &mut len) };
    let mut buf = vec![0u64; (len as usize).div_ceil(8)]; // выравнивание записей – 8 байт
    if len == 0 || unsafe { GetLogicalProcessorInformationEx(RelationProcessorCore, buf.as_mut_ptr().cast(), &mut len) } == 0 {
        return vec![];
    }
    let (mut out, mut off) = (vec![], 0usize);
    while off < len as usize {
        // SAFETY: Windows заполнила len байт записями переменной длины; Size – длина каждой
        let (info, size) = unsafe {
            let p = buf.as_ptr().cast::<u8>().add(off).cast::<SYSTEM_LOGICAL_PROCESSOR_INFORMATION_EX>();
            (&(*p).Anonymous.Processor, (*p).Size as usize)
        };
        let masks = unsafe { std::slice::from_raw_parts(info.GroupMask.as_ptr(), info.GroupCount as usize) };
        out.push((info.EfficiencyClass, masks.iter().map(|m| (m.Group, m.Mask)).collect()));
        off += size.max(8);
    }
    out
}

#[cfg(not(windows))]
fn cores() -> Vec<(u8, Vec<(u16, usize)>)> {
    vec![]
}

/// Гибридный процессор – все потоки быстрых ядер, обычный – по потоку на ядро.
pub fn threads() -> usize {
    threads_of(&cores())
}

fn threads_of(cores: &[(u8, Vec<(u16, usize)>)]) -> usize {
    let Some(top) = cores.iter().map(|c| c.0).max() else {
        return std::thread::available_parallelism().map_or(8, |n| n.get().min(8));
    };
    if cores.iter().all(|c| c.0 == top) {
        return cores.len();
    }
    cores.iter().filter(|c| c.0 == top).flat_map(|c| &c.1).map(|m| m.1.count_ones() as usize).sum()
}

/// Whisper считает на всех ядрах (FullSpeed): к потокам быстрых – по потоку на половину экономных, остальные – другим
/// программам. Кодировщик large-v3-turbo от этого быстрее на 12% (i5-13500H, 2026-12-26). Заданное вручную число – как есть.
pub fn wide(threads: usize) -> usize {
    if threads == self::threads() { wide_of(threads, &cores()) } else { threads }
}

fn wide_of(threads: usize, cores: &[(u8, Vec<(u16, usize)>)]) -> usize {
    let top = cores.iter().map(|c| c.0).max().unwrap_or(0);
    threads + cores.iter().filter(|c| c.0 != top).count() / 2
}

/// Закрепить программу за быстрыми ядрами гибридного процессора.
#[cfg(windows)]
pub fn pin(threads: usize) {
    use windows_sys::Win32::System::Threading::{GetCurrentProcess, SetProcessAffinityMask};
    let cores = cores();
    let top = cores.iter().map(|c| c.0).max().unwrap_or(0);
    if cores.iter().all(|c| c.0 == top) || cores.iter().flat_map(|c| &c.1).any(|m| m.0 != 0) {
        return;
    }
    let mask = cores.iter().filter(|c| c.0 == top).flat_map(|c| &c.1).fold(0, |a, m| a | m.1);
    if threads <= mask.count_ones() as usize {
        unsafe { SetProcessAffinityMask(GetCurrentProcess(), mask) };
    }
}

#[cfg(not(windows))]
pub fn pin(_threads: usize) {}

/// Не давать Windows притормаживать этот поток, когда окно свёрнуто или закрыто другим. onnxruntime ждёт свои
/// потоки из вызывающего, и придержанный вызывающий держит всех: разметка голосов в 7 минутах записи шла 62 с
/// вместо 29 (i5-13500H, 2026-12-22). transcribe.cpp делает это для своих потоков сам.
#[cfg(windows)]
pub fn full_speed() {
    use windows_sys::Win32::System::Threading::*;
    let state = THREAD_POWER_THROTTLING_STATE {
        Version: THREAD_POWER_THROTTLING_CURRENT_VERSION,
        ControlMask: THREAD_POWER_THROTTLING_EXECUTION_SPEED,
        StateMask: 0,
    };
    // Windows старше 10 1709 откажет – тогда всё идёт, как шло
    unsafe { SetThreadInformation(GetCurrentThread(), ThreadPowerThrottling, (&raw const state).cast(), size_of_val(&state) as u32) };
}

#[cfg(not(windows))]
pub fn full_speed() {}

/// То же для всей программы, пока значение живо: движок Whisper сам этого не просит, и не на переднем
/// плане он считает вдвое дольше. Насовсем нельзя: onnxruntime (разметка голосов) от этого медленнее. И закрепление за
/// быстрыми ядрами (pin) ему во вред, в отличие от GigaAM: на всех ядрах текст готов на 15% раньше (i5-13500H).
pub struct FullSpeed(usize); // прежнее закрепление

impl FullSpeed {
    pub fn new() -> Self {
        process_throttling(true);
        Self(affinity(None))
    }
}

impl Default for FullSpeed {
    fn default() -> Self {
        Self::new()
    }
}

impl Drop for FullSpeed {
    fn drop(&mut self) {
        process_throttling(false);
        affinity(Some(self.0));
    }
}

/// Закрепить программу за ядрами маски, None – за всеми. Ответ – что было; 0 – не узнали или групп ядер несколько.
#[cfg(windows)]
fn affinity(mask: Option<usize>) -> usize {
    use windows_sys::Win32::System::Threading::{GetCurrentProcess, GetProcessAffinityMask, SetProcessAffinityMask};
    let (mut was, mut all) = (0, 0);
    unsafe {
        GetProcessAffinityMask(GetCurrentProcess(), &mut was, &mut all);
        let mask = mask.unwrap_or(all);
        if mask != 0 && was != 0 && mask != was {
            SetProcessAffinityMask(GetCurrentProcess(), mask);
        }
    }
    was
}

#[cfg(not(windows))]
fn affinity(_mask: Option<usize>) -> usize {
    0
}

/// off – не притормаживать; иначе решает Windows, как обычно.
#[cfg(windows)]
fn process_throttling(off: bool) {
    use windows_sys::Win32::System::Threading::*;
    let state = PROCESS_POWER_THROTTLING_STATE {
        Version: PROCESS_POWER_THROTTLING_CURRENT_VERSION,
        ControlMask: if off { PROCESS_POWER_THROTTLING_EXECUTION_SPEED } else { 0 },
        StateMask: 0,
    };
    unsafe { SetProcessInformation(GetCurrentProcess(), ProcessPowerThrottling, (&raw const state).cast(), size_of_val(&state) as u32) };
}

#[cfg(not(windows))]
fn process_throttling(_off: bool) {}

/// Есть ли у процессора и быстрые, и экономные ядра.
pub fn hybrid() -> bool {
    let cores = cores();
    cores.iter().any(|c| c.0 != cores[0].0)
}

#[cfg(test)]
#[cfg(windows)]
mod tests {
    use super::*;

    #[test]
    fn threads_are_for_fast_cores() {
        let core = |class, mask| (class, vec![(0u16, mask)]);
        assert_eq!(threads_of(&[core(1, 0b11), core(1, 0b1100), core(0, 1 << 4), core(0, 1 << 5)]), 4); // гибридный: по два потока быстрых
        assert_eq!(threads_of(&[core(0, 0b11), core(0, 0b1100)]), 2); // обычный: по одному на ядро
        assert!((1..=8).contains(&threads_of(&[]))); // Windows не сказала
        assert!(threads() >= 1);
        assert_eq!(wide_of(4, &[core(1, 0b11), core(1, 0b1100), core(0, 1 << 4), core(0, 1 << 5)]), 5);
        assert_eq!(wide_of(2, &[core(0, 0b11), core(0, 0b1100)]), 2);
    }

    #[test]
    fn whisper_gets_all_cores_and_gives_them_back() {
        let all = affinity(None);
        affinity(Some(1));
        {
            let _fast = FullSpeed::new();
            assert_eq!(affinity(None), all);
        }
        assert_eq!(affinity(Some(all)), 1);
    }
}

//! Сколько потоков давать распознаванию и закрепление за быстрыми ядрами (asr/devices.py).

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
    let cores = cores();
    let Some(top) = cores.iter().map(|c| c.0).max() else {
        return std::thread::available_parallelism().map_or(8, |n| n.get().min(8));
    };
    if cores.iter().all(|c| c.0 == top) {
        return cores.len();
    }
    cores.iter().filter(|c| c.0 == top).flat_map(|c| &c.1).map(|m| m.1.count_ones() as usize).sum()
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

/// Есть ли у процессора и быстрые, и экономные ядра.
pub fn hybrid() -> bool {
    let cores = cores();
    cores.iter().any(|c| c.0 != cores[0].0)
}

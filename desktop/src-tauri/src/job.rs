//! Sidecar process-tree cleanup: the Python sidecar and every child it spawns
//! are terminated when the handle is closed (including when the Tauri process
//! crashes or the user closes the window).
//!
//! Windows uses a Job Object (``KILL_ON_JOB_CLOSE``); Unix places the child in
//! its own process group (see ``service.rs``) and kills the whole group.

#[cfg(windows)]
mod imp {
    use std::ffi::c_void;
    use std::mem::size_of;
    use std::ptr::null;

    use windows_sys::Win32::Foundation::{CloseHandle, GetLastError, HANDLE};
    use windows_sys::Win32::System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, JobObjectExtendedLimitInformation,
        SetInformationJobObject, TerminateJobObject, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    };
    use windows_sys::Win32::System::Threading::{
        OpenProcess, PROCESS_SET_QUOTA, PROCESS_TERMINATE,
    };

    pub struct JobHandle(HANDLE);

    // The handle is owned by the manager and only used from one thread at a time.
    unsafe impl Send for JobHandle {}
    unsafe impl Sync for JobHandle {}

    fn last_error(context: &str) -> String {
        let code = unsafe { GetLastError() };
        format!("{context}: {}", std::io::Error::from_raw_os_error(code as i32))
    }

    impl JobHandle {
        pub fn new() -> Result<Self, String> {
            unsafe {
                let handle = CreateJobObjectW(null(), null());
                if handle.is_null() {
                    return Err(last_error("CreateJobObjectW failed"));
                }
                let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = std::mem::zeroed();
                info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
                let ok = SetInformationJobObject(
                    handle,
                    JobObjectExtendedLimitInformation,
                    &info as *const _ as *const c_void,
                    size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
                );
                if ok == 0 {
                    let error = last_error("SetInformationJobObject failed");
                    CloseHandle(handle);
                    return Err(error);
                }
                Ok(Self(handle))
            }
        }

        pub fn assign(&self, pid: u32) -> Result<(), String> {
            unsafe {
                let process = OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, 0, pid);
                if process.is_null() {
                    return Err(last_error("OpenProcess failed"));
                }
                let ok = AssignProcessToJobObject(self.0, process);
                CloseHandle(process);
                if ok == 0 {
                    return Err(last_error("AssignProcessToJobObject failed"));
                }
                Ok(())
            }
        }

        pub fn terminate(&self) {
            unsafe {
                TerminateJobObject(self.0, 1);
            }
        }
    }

    impl Drop for JobHandle {
        fn drop(&mut self) {
            unsafe {
                CloseHandle(self.0);
            }
        }
    }
}

#[cfg(unix)]
mod imp {
    use std::sync::atomic::{AtomicI32, Ordering};

    pub struct JobHandle {
        pgid: AtomicI32,
    }

    impl JobHandle {
        pub fn new() -> Result<Self, String> {
            Ok(Self {
                pgid: AtomicI32::new(0),
            })
        }

        /// The child is spawned with ``process_group(0)``, so its pgid equals
        /// its pid and killing ``-pgid`` reaps every descendant it started.
        pub fn assign(&self, pid: u32) -> Result<(), String> {
            self.pgid.store(pid as i32, Ordering::SeqCst);
            Ok(())
        }

        pub fn terminate(&self) {
            let pgid = self.pgid.swap(0, Ordering::SeqCst);
            if pgid > 0 {
                unsafe {
                    libc::kill(-pgid, libc::SIGKILL);
                }
            }
        }
    }
}

#[cfg(not(any(windows, unix)))]
mod imp {
    pub struct JobHandle;

    impl JobHandle {
        pub fn new() -> Result<Self, String> {
            Ok(Self)
        }

        pub fn assign(&self, _pid: u32) -> Result<(), String> {
            Ok(())
        }

        pub fn terminate(&self) {}
    }
}

pub use imp::JobHandle;

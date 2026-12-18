//! Runs one ffmpeg child: slot, input, sandbox check, log, limits, and its end.
//!
//! [`Runner::start`] waits for a slot (`decode.concurrency`), prepares the input (pipe or capped
//! copy, [`super::input`]), spawns the child in the sandbox, confirms the sandbox from
//! `/proc/<pid>/status` before a byte of media is handed over, and returns a [`Running`]: the
//! child's stdout for the caller to read, its parsed log header, and its end. One supervising
//! task per child owns the process; it ends the child when the caller drops the [`Running`]
//! (cancellation), when the wall clock passes, or when the child exits, and always reaps it
//! (close input, SIGTERM, SIGKILL through the pidfd). A child that outlives even SIGKILL keeps its
//! slot until the kernel lets it go, and is counted in `ot_engine_decode_unreaped_children`.

use std::ffi::OsString;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::time::Duration;

use tokio::io::AsyncReadExt as _;
use tokio::process::{ChildStderr, ChildStdout};
use tokio::sync::{OwnedSemaphorePermit, Semaphore, oneshot, watch};
use tokio::time::Instant;
use tokio_util::sync::{CancellationToken, DropGuard};

use super::args::{OutputKind, Recipe, SubtitleMuxSpec, Tool};
use super::input::{InputError, feed, needs_seeking, spool};
use super::log::{Header, LogParser};
use crate::child::{ChildCommand, ExitKind, OsSupervisor, Spawned, Supervisor, reap, spawn_child};
use crate::metrics::{DecodeMetrics, NoMetrics};
use crate::sandbox::{SandboxPolicy, status_confirms_sandbox};
use crate::source::{FetchError, MediaSource};

/// Settings of the runner that are not per job.
#[derive(Debug, Clone)]
pub struct RunnerSettings {
    /// The ffmpeg binary (`decode.ffmpeg_path`). Its libraries are looked up in `<prefix>/lib`,
    /// where `<prefix>` is the binary's grandparent, and in the system library directories.
    pub ffmpeg: PathBuf,
    /// Where seekable copies of the input go (under `scratch.spool_dir`).
    pub input_spool_dir: PathBuf,
    /// Largest source copied there (`decode.input_spool_max_mib`).
    pub input_spool_max_bytes: u64,
    /// Where file outputs are written.
    pub output_dir: PathBuf,
    /// Size of one source read fed to the child (`decode.read_chunk_mib`).
    pub read_chunk_bytes: u32,
    /// Wait before SIGTERM, after it, and after SIGKILL.
    pub reap_grace: Duration,
    /// Children alive at once (`decode.concurrency`).
    pub max_concurrent: usize,
}

/// System directories the dynamic loader and ffmpeg's libraries live in.
const SYSTEM_RUNTIME: &[&str] = &[
    "/lib",
    "/lib64",
    "/usr/lib",
    "/usr/lib64",
    "/usr/local/lib",
    "/etc/ld.so.cache",
];

/// The GPU profile's device files: the control device, the unified-memory devices and one
/// `/dev/nvidiaN` per card the container was given (only those exist in a container, with the
/// NVIDIA Container Toolkit's `video` capability for NVDEC and NVENC).
const GPU_CONTROL_DEVICES: &[&str] =
    &["/dev/nvidiactl", "/dev/nvidia-uvm", "/dev/nvidia-uvm-tools"];

/// What the CUDA driver reads besides its libraries (which live under [`SYSTEM_RUNTIME`]),
/// traced on GPU 1: its parameters and cards, the device numbers (`/proc/devices`, without which
/// it runs the setuid `nvidia-modprobe` to create the UVM node, and the filter kills the fork),
/// the CPUs and the lowest mappable address, the kernel modules' state, and the application
/// profiles. Its own `/proc/<pid>` the child grants itself ([`crate::sandbox::SandboxPolicy::gpu`]).
const GPU_RUNTIME: &[&str] = &[
    "/proc/driver/nvidia",
    "/proc/devices",
    "/proc/cpuinfo",
    "/proc/sys/vm/mmap_min_addr",
    "/sys/module/nvidia",
    "/sys/module/nvidia_uvm",
    "/sys/devices",
    "/sys/bus/pci",
    "/usr/share/nvidia",
];

/// The parent's variables a GPU child inherits, so it opens the card the engine opened (the
/// engine's ordinal 0 under the same `CUDA_VISIBLE_DEVICES`).
const GPU_ENV: &[&str] = &["CUDA_VISIBLE_DEVICES", "CUDA_DEVICE_ORDER"];

/// The `/dev/nvidiaN` card devices present.
fn card_devices() -> Vec<PathBuf> {
    let Ok(dir) = std::fs::read_dir("/dev") else {
        return Vec::new();
    };
    dir.filter_map(Result::ok)
        .map(|e| e.path())
        .filter(|p| {
            p.file_name()
                .and_then(|n| n.to_str())
                .and_then(|n| n.strip_prefix("nvidia"))
                .is_some_and(|n| !n.is_empty() && n.bytes().all(|b| b.is_ascii_digit()))
        })
        .collect()
}

/// Limits of one child.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Limits {
    /// `RLIMIT_CPU` in seconds.
    pub cpu_seconds: u32,
    /// `RLIMIT_AS` in MiB.
    pub address_space_mib: u32,
    /// Wall clock of the whole run.
    pub wall_clock: Duration,
    /// Niceness of the child at least ([`SandboxPolicy::nice`]); 0 for a job that is not
    /// background work.
    pub nice: i32,
}

/// The files a child is given to read: the one named on its command line, and the files that
/// one lists (a concat list names the parts).
#[derive(Default)]
struct Files {
    input: Option<PathBuf>,
    also_readable: Vec<PathBuf>,
}

/// How the input of one child is prepared: always from a seekable copy, and with a second input
/// file the child may read (the SRT of a subtitle mux).
#[derive(Default)]
struct InputPlan {
    force_copy: bool,
    extra_input: Option<tempfile::NamedTempFile>,
}

/// Why a child could not be started.
#[derive(Debug, thiserror::Error)]
pub enum StartError {
    /// The input could not be prepared.
    #[error(transparent)]
    Input(#[from] InputError),
    /// No slot came free within the wall clock.
    #[error("no decoder slot within the wall clock")]
    NoSlot,
    /// The sandbox could not be prepared, or the spawn failed.
    #[error("spawn: {0}")]
    Spawn(std::io::Error),
}

/// How a run ended.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Ended {
    /// The child exited by itself.
    Exited,
    /// The caller dropped the [`Running`].
    Cancelled,
    /// The wall clock passed.
    WallClock,
    /// The child was not sandboxed; it was ended before it got any input.
    SandboxRefused,
}

/// What a finished run reports.
#[derive(Debug)]
pub struct Finished {
    /// How it ended.
    pub ended: Ended,
    /// The child's exit; `None` when it outlived SIGKILL and the grace.
    pub exit: Option<ExitKind>,
    /// Its log.
    pub log: LogParser,
    /// A failure reading the source while feeding it.
    pub source_error: Option<FetchError>,
}

impl Finished {
    /// Whether the child exited by itself with status 0.
    pub fn succeeded(&self) -> bool {
        self.ended == Ended::Exited && self.exit == Some(ExitKind::Code(0))
    }
}

/// A running child.
#[derive(Debug)]
pub struct Running {
    /// The child's stdout (empty for a file output).
    pub stdout: ChildStdout,
    /// The output file, for a file output. Removed when dropped; the caller persists it after a
    /// successful run.
    pub output_file: Option<tempfile::TempPath>,
    header: watch::Receiver<Option<Header>>,
    done: oneshot::Receiver<Finished>,
    _cancel: DropGuard,
}

impl Running {
    /// The log header, once the child printed it; `None` if it ended first.
    pub async fn header(&mut self) -> Option<Header> {
        self.header
            .wait_for(Option::is_some)
            .await
            .ok()
            .and_then(|h| h.clone())
    }

    /// Waits for the child to end and be reaped.
    pub async fn finish(self) -> Finished {
        let Self { done, _cancel, .. } = self;
        await_finished(done).await
    }

    /// Splits off stdout, for a caller that streams it and learns how the child ended only at
    /// the end of the stream. Dropping [`Exit`] ends the child, as dropping the [`Running`] does.
    #[must_use]
    pub fn split_stdout(self) -> (ChildStdout, Exit) {
        let Self {
            stdout,
            done,
            _cancel,
            ..
        } = self;
        (
            stdout,
            Exit {
                done: Box::pin(await_finished(done)),
                _cancel,
            },
        )
    }
}

async fn await_finished(done: oneshot::Receiver<Finished>) -> Finished {
    match done.await {
        Ok(finished) => finished,
        // The supervising task never drops its sender without sending; if the runtime is
        // shutting down, report what is known.
        Err(_) => Finished {
            ended: Ended::Cancelled,
            exit: None,
            log: LogParser::default(),
            source_error: None,
        },
    }
}

/// How a child whose stdout was split off ended; resolves once it is reaped.
pub struct Exit {
    done: std::pin::Pin<Box<dyn Future<Output = Finished> + Send>>,
    _cancel: DropGuard,
}

impl std::fmt::Debug for Exit {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Exit").finish_non_exhaustive()
    }
}

impl Future for Exit {
    type Output = Finished;

    fn poll(
        mut self: std::pin::Pin<&mut Self>,
        cx: &mut std::task::Context<'_>,
    ) -> std::task::Poll<Finished> {
        self.done.as_mut().poll(cx)
    }
}

/// Starts ffmpeg children.
pub struct Runner {
    settings: RunnerSettings,
    supervisor: Arc<dyn Supervisor>,
    metrics: Arc<dyn DecodeMetrics>,
    slots: Arc<Semaphore>,
    unreaped: Arc<AtomicUsize>,
}

impl std::fmt::Debug for Runner {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Runner")
            .field("settings", &self.settings)
            .field("free_slots", &self.slots.available_permits())
            .field("unreaped", &self.unreaped)
            .finish_non_exhaustive()
    }
}

impl Runner {
    /// A runner that signals through the kernel and discards metrics.
    pub fn new(settings: RunnerSettings) -> Self {
        Self::with(settings, Arc::new(OsSupervisor), Arc::new(NoMetrics))
    }

    /// A runner with explicit supervision and metrics.
    pub fn with(
        settings: RunnerSettings,
        supervisor: Arc<dyn Supervisor>,
        metrics: Arc<dyn DecodeMetrics>,
    ) -> Self {
        Self {
            slots: Arc::new(Semaphore::new(settings.max_concurrent.max(1))),
            unreaped: Arc::new(AtomicUsize::new(0)),
            settings,
            supervisor,
            metrics,
        }
    }

    /// The settings.
    pub fn settings(&self) -> &RunnerSettings {
        &self.settings
    }

    /// Children that outlived SIGKILL and are still running. Their slots stay taken.
    pub fn unreaped_children(&self) -> usize {
        self.unreaped.load(Ordering::Relaxed)
    }

    fn prefix_lib(&self) -> Option<PathBuf> {
        self.settings
            .ffmpeg
            .parent()
            .and_then(Path::parent)
            .map(|p| p.join("lib"))
    }

    /// The sandboxed command of a query of a binary itself (`-version`, `-encoders`,
    /// `-h decoder=h264`).
    pub(crate) fn query_command(&self, tool: Tool, query: &[&str]) -> ChildCommand {
        let limits = Limits {
            cpu_seconds: 30,
            address_space_mib: 1024,
            wall_clock: Duration::from_secs(30),
            nice: 0,
        };
        let recipe = match tool {
            Tool::Ffmpeg => Recipe::audio_decode(0),
            Tool::Ffprobe => Recipe::probe_json(),
        };
        let mut command = self.command(&recipe, &Files::default(), None, limits);
        command.args = std::iter::once("-hide_banner")
            .chain(query.iter().copied())
            .map(OsString::from)
            .collect();
        command
    }

    /// The binary of `tool`: `ffprobe` is `ffmpeg`'s sibling in the same `bin` directory.
    fn program(&self, tool: Tool) -> PathBuf {
        match tool {
            Tool::Ffmpeg => self.settings.ffmpeg.clone(),
            Tool::Ffprobe => self.settings.ffmpeg.with_file_name("ffprobe"),
        }
    }

    fn command(
        &self,
        recipe: &Recipe,
        files: &Files,
        output: Option<&Path>,
        limits: Limits,
    ) -> ChildCommand {
        let program = self.program(recipe.tool());
        let mut runtime_paths: Vec<PathBuf> = SYSTEM_RUNTIME.iter().map(PathBuf::from).collect();
        runtime_paths.push(program.clone());
        let mut env = Vec::new();
        if let Some(lib) = self.prefix_lib().filter(|l| l.is_dir()) {
            env.push((
                OsString::from("LD_LIBRARY_PATH"),
                lib.clone().into_os_string(),
            ));
            runtime_paths.push(lib);
        }
        let max_output_bytes = match recipe.output() {
            OutputKind::File { max_bytes } => max_bytes,
            OutputKind::Stdout => 0,
        };
        // The GPU profile: the card's device files, what the driver reads, the parent's card
        // selection, and no JIT cache (the driver would write it under $HOME, which the child
        // may not; `scale_cuda`'s PTX is compiled at every start instead).
        let mut devices = Vec::new();
        if recipe.uses_gpu() {
            devices = GPU_CONTROL_DEVICES.iter().map(PathBuf::from).collect();
            devices.extend(card_devices());
            runtime_paths.extend(GPU_RUNTIME.iter().map(PathBuf::from));
            env.extend(
                GPU_ENV
                    .iter()
                    .filter_map(|k| std::env::var_os(k).map(|v| (OsString::from(k), v))),
            );
            env.push(("CUDA_CACHE_DISABLE".into(), "1".into()));
        }
        let mut readable_files: Vec<PathBuf> = files.input.iter().cloned().collect();
        readable_files.extend(files.also_readable.iter().cloned());
        ChildCommand {
            program,
            args: recipe.command_line(files.input.as_deref(), output),
            env,
            sandbox: SandboxPolicy {
                cpu_seconds: limits.cpu_seconds,
                address_space_mib: limits.address_space_mib,
                runtime_paths,
                readable_files,
                writable_file: output.map(Path::to_owned),
                max_output_bytes,
                devices,
                gpu: recipe.uses_gpu(),
                nice: limits.nice,
            },
        }
    }

    /// Starts `recipe` over `source`, which the child reads from a pipe unless its container
    /// needs seeking.
    ///
    /// # Errors
    /// [`StartError`]; nothing is left running.
    pub async fn start(
        &self,
        recipe: &Recipe,
        source: Arc<dyn MediaSource>,
        limits: Limits,
    ) -> Result<Running, StartError> {
        self.start_input(recipe, source, limits, InputPlan::default())
            .await
    }

    /// As [`Runner::start`], but the child always reads a seekable copy: for a question a pipe
    /// cannot answer (the length of a WAV or an MP3, which a container only knows from its
    /// size). Refused with `InputError::TooLarge` past `decode.input_spool_max_mib`.
    ///
    /// # Errors
    /// [`StartError`]; nothing is left running.
    pub async fn start_seekable(
        &self,
        recipe: &Recipe,
        source: Arc<dyn MediaSource>,
        limits: Limits,
    ) -> Result<Running, StartError> {
        self.start_input(
            recipe,
            source,
            limits,
            InputPlan {
                force_copy: true,
                extra_input: None,
            },
        )
        .await
    }

    /// Starts a subtitle mux over `source` with the SRT text `subtitles` as a second input: the
    /// text is written to a file here, so no caller text reaches a command line, and the child is
    /// let read it.
    ///
    /// # Errors
    /// [`StartError`]; nothing is left running.
    pub async fn start_subtitle_mux(
        &self,
        spec: &SubtitleMuxSpec,
        source: Arc<dyn MediaSource>,
        subtitles: &[u8],
        limits: Limits,
    ) -> Result<Running, StartError> {
        std::fs::create_dir_all(&self.settings.input_spool_dir).map_err(StartError::Spawn)?;
        let mut srt = tempfile::Builder::new()
            .prefix("subtitles-")
            .suffix(".srt")
            .tempfile_in(&self.settings.input_spool_dir)
            .map_err(StartError::Spawn)?;
        std::io::Write::write_all(&mut srt, subtitles).map_err(StartError::Spawn)?;
        let recipe = Recipe::subtitle_mux(spec, srt.path());
        self.start_input(
            &recipe,
            source,
            limits,
            InputPlan {
                force_copy: false,
                extra_input: Some(srt),
            },
        )
        .await
    }

    async fn start_input(
        &self,
        recipe: &Recipe,
        source: Arc<dyn MediaSource>,
        limits: Limits,
        plan: InputPlan,
    ) -> Result<Running, StartError> {
        let InputPlan {
            force_copy,
            extra_input,
        } = plan;
        let budget = self.budget(limits).await?;
        let copy = force_copy || needs_seeking(&*source).await.map_err(InputError::from)?;
        let spooled = if copy {
            Some(
                spool(
                    &*source,
                    &self.settings.input_spool_dir,
                    self.settings.input_spool_max_bytes,
                    self.settings.read_chunk_bytes,
                )
                .await?,
            )
        } else {
            None
        };
        let files = Files {
            input: spooled.as_ref().map(|file| file.path().to_owned()),
            also_readable: extra_input
                .iter()
                .map(|file| file.path().to_owned())
                .collect(),
        };
        let feeder = spooled
            .is_none()
            .then_some((source, self.settings.read_chunk_bytes));
        let input = Input {
            files,
            feeder,
            held: Box::new((spooled, extra_input)),
        };
        self.launch(recipe, input, budget).await
    }

    /// Starts `recipe` (a concat recipe) over `parts`, which the child reads in place: the list
    /// the concat demuxer reads is written here, so no caller text reaches a command line.
    ///
    /// # Errors
    /// [`StartError`]; `Spawn` for a part whose path cannot be written to a concat list.
    pub async fn start_concat(
        &self,
        recipe: &Recipe,
        parts: &[PathBuf],
        limits: Limits,
    ) -> Result<Running, StartError> {
        let budget = self.budget(limits).await?;
        let list = self.concat_list(parts)?;
        let files = Files {
            input: Some(list.path().to_owned()),
            also_readable: parts.to_vec(),
        };
        let input = Input {
            files,
            feeder: None,
            held: Box::new(list),
        };
        self.launch(recipe, input, budget).await
    }

    /// Starts `recipe` over a local file the caller owns, read in place (Landlock grants it
    /// read-only): for a caller that keeps its own copy of the source, as the playback cache does,
    /// so that a restart never copies or re-pipes it.
    ///
    /// # Errors
    /// [`StartError`]; nothing is left running.
    pub async fn start_file(
        &self,
        recipe: &Recipe,
        path: &Path,
        limits: Limits,
    ) -> Result<Running, StartError> {
        let budget = self.budget(limits).await?;
        let files = Files {
            input: Some(path.to_owned()),
            also_readable: Vec::new(),
        };
        let input = Input {
            files,
            feeder: None,
            held: Box::new(()),
        };
        self.launch(recipe, input, budget).await
    }

    /// Waits for a child slot within the wall clock of `limits`, which starts now.
    async fn budget(&self, limits: Limits) -> Result<Budget, StartError> {
        let deadline = Instant::now() + limits.wall_clock;
        let permit = tokio::time::timeout_at(deadline, Arc::clone(&self.slots).acquire_owned())
            .await
            .map_err(|_| StartError::NoSlot)?
            .map_err(|_| StartError::NoSlot)?;
        Ok(Budget {
            limits,
            deadline,
            permit,
        })
    }

    /// The list file of the concat demuxer (`file '<path>'` lines). Its format has no escape for
    /// a line break, so a path holding one is refused.
    fn concat_list(&self, parts: &[PathBuf]) -> Result<tempfile::NamedTempFile, StartError> {
        let mut text = String::new();
        for part in parts {
            let path = part
                .to_str()
                .filter(|p| !p.contains(['\n', '\r', '\0']))
                .ok_or_else(|| {
                    StartError::Spawn(std::io::Error::other("a part path cannot be listed"))
                })?;
            text.push_str(&format!("file '{}'\n", path.replace('\'', "'\\''")));
        }
        std::fs::create_dir_all(&self.settings.input_spool_dir).map_err(StartError::Spawn)?;
        let mut list = tempfile::Builder::new()
            .prefix("concat-")
            .suffix(".txt")
            .tempfile_in(&self.settings.input_spool_dir)
            .map_err(StartError::Spawn)?;
        std::io::Write::write_all(&mut list, text.as_bytes()).map_err(StartError::Spawn)?;
        Ok(list)
    }

    async fn launch(
        &self,
        recipe: &Recipe,
        input: Input,
        budget: Budget,
    ) -> Result<Running, StartError> {
        let Input {
            files,
            feeder,
            held,
        } = input;
        let Budget {
            limits,
            deadline,
            permit,
        } = budget;
        let output = match recipe.output() {
            OutputKind::Stdout => None,
            OutputKind::File { .. } => Some(self.output_file(recipe.output_suffix())?),
        };
        let command = self.command(
            recipe,
            &files,
            output.as_ref().map(tempfile::TempPath::as_ref),
            limits,
        );
        let mut spawned = spawn_child(&command).await.map_err(StartError::Spawn)?;
        let (Some(stdout), Some(stderr), Some(stdin)) = (
            spawned.child.stdout.take(),
            spawned.child.stderr.take(),
            spawned.child.stdin.take(),
        ) else {
            return Err(StartError::Spawn(std::io::Error::other(
                "the child has no pipes",
            )));
        };
        let cancel = CancellationToken::new();
        let (header_tx, header) = watch::channel(None);
        let (done_tx, done) = oneshot::channel();
        let task = Supervise {
            grace: self.settings.reap_grace,
            supervisor: Arc::clone(&self.supervisor),
            metrics: Arc::clone(&self.metrics),
            unreaped: Arc::clone(&self.unreaped),
            cancel: cancel.clone(),
            deadline,
        };
        let feeder = match feeder {
            Some((source, chunk)) => Some((source, stdin, chunk)),
            None => {
                drop(stdin);
                None
            }
        };
        tokio::spawn(async move {
            // The input copy or list lives as long as the child.
            let _held = held;
            let io = ChildIo {
                feeder,
                stderr,
                header_tx,
            };
            let finished = task.run(spawned, io, permit).await;
            let _ = done_tx.send(finished);
        });
        Ok(Running {
            stdout,
            output_file: output,
            header,
            done,
            _cancel: cancel.drop_guard(),
        })
    }

    fn output_file(&self, suffix: &str) -> Result<tempfile::TempPath, StartError> {
        std::fs::create_dir_all(&self.settings.output_dir).map_err(StartError::Spawn)?;
        tempfile::Builder::new()
            .prefix("output-")
            .suffix(suffix)
            .tempfile_in(&self.settings.output_dir)
            .map(tempfile::NamedTempFile::into_temp_path)
            .map_err(StartError::Spawn)
    }
}

/// How a child's input reaches it: the files it may read, the source piped into its stdin (with
/// the chunk size) when it reads none, and whatever must live as long as the child does (the
/// spooled copy, the concat list).
struct Input {
    files: Files,
    feeder: Option<(Arc<dyn MediaSource>, u32)>,
    held: Box<dyn std::any::Any + Send>,
}

/// A child's reserved run: its slot, its limits and the deadline their wall clock gives.
struct Budget {
    limits: Limits,
    deadline: Instant,
    permit: OwnedSemaphorePermit,
}

struct Supervise {
    grace: Duration,
    supervisor: Arc<dyn Supervisor>,
    metrics: Arc<dyn DecodeMetrics>,
    unreaped: Arc<AtomicUsize>,
    cancel: CancellationToken,
    deadline: Instant,
}

type Feed = (Arc<dyn MediaSource>, tokio::process::ChildStdin, u32);

/// The child's input feed and log, handed to its supervising task.
struct ChildIo {
    feeder: Option<Feed>,
    stderr: ChildStderr,
    header_tx: watch::Sender<Option<Header>>,
}

impl Supervise {
    async fn run(
        self,
        mut spawned: Spawned,
        io: ChildIo,
        permit: OwnedSemaphorePermit,
    ) -> Finished {
        let ChildIo {
            feeder,
            stderr,
            header_tx,
        } = io;
        let log_task = tokio::spawn(read_log(stderr, header_tx));
        let sandboxed = confirm_sandbox(spawned.child.id()).await;
        let feed_task = match feeder {
            Some((source, stdin, chunk)) if sandboxed => {
                Some(tokio::spawn(feed(source, stdin, chunk)))
            }
            // Not sandboxed: the child never gets a byte; its stdin closes here.
            _ => None,
        };
        let ended = if sandboxed {
            tokio::select! {
                biased;
                () = self.cancel.cancelled() => Ended::Cancelled,
                () = tokio::time::sleep_until(self.deadline) => Ended::WallClock,
                _ = spawned.child.wait() => Ended::Exited,
            }
        } else {
            Ended::SandboxRefused
        };
        let source_error = match feed_task {
            Some(task) if task.is_finished() => task.await.ok().and_then(Result::err),
            Some(task) => {
                // Closing stdin is how a child is told to stop reading.
                task.abort();
                None
            }
            None => None,
        };
        let reaped = reap(&mut spawned, self.grace, &*self.supervisor).await;
        self.supervisor.reaped(&reaped);
        if reaped.exit.is_none() {
            self.keep_until_gone(spawned, permit);
            return Finished {
                ended,
                exit: None,
                log: LogParser::default(),
                source_error,
            };
        } else {
            drop(permit);
        }
        let log = tokio::time::timeout(self.grace, log_task)
            .await
            .ok()
            .and_then(Result::ok)
            .unwrap_or_default();
        Finished {
            ended,
            exit: reaped.exit,
            log,
            source_error,
        }
    }

    /// A child that outlived SIGKILL (stuck in the kernel) keeps its slot until it is gone.
    fn keep_until_gone(&self, mut spawned: Spawned, permit: OwnedSemaphorePermit) {
        self.unreaped.fetch_add(1, Ordering::Relaxed);
        self.metrics.unreaped_children(1);
        let (unreaped, metrics) = (Arc::clone(&self.unreaped), Arc::clone(&self.metrics));
        tokio::spawn(async move {
            // Unbounded on purpose: this only watches a SIGKILLed process the kernel has not
            // released yet (uninterruptible sleep); nothing else can end it.
            let _ = spawned.child.wait().await;
            unreaped.fetch_sub(1, Ordering::Relaxed);
            metrics.unreaped_children(-1);
            drop(permit);
        });
    }
}

/// The child's sandbox, from `/proc/<pid>/status`. The spawn returns after `exec`, so the
/// filter is already installed when this reads it.
async fn confirm_sandbox(pid: Option<u32>) -> bool {
    let Some(pid) = pid else { return false };
    tokio::fs::read_to_string(format!("/proc/{pid}/status"))
        .await
        .is_ok_and(|s| status_confirms_sandbox(&s))
}

/// Reads stderr to its end, line by line, bounded, publishing the header once it is complete.
async fn read_log(mut stderr: ChildStderr, header_tx: watch::Sender<Option<Header>>) -> LogParser {
    let mut log = LogParser::default();
    let mut buf = [0u8; 4096];
    let mut line: Vec<u8> = Vec::with_capacity(super::log::MAX_LINE);
    loop {
        let n = match stderr.read(&mut buf).await {
            Ok(0) | Err(_) => break,
            Ok(n) => n,
        };
        for &byte in &buf[..n] {
            if byte == b'\n' || byte == b'\r' {
                if !line.is_empty() && log.push(&String::from_utf8_lossy(&line)) {
                    header_tx.send_replace(log.header().cloned());
                }
                line.clear();
            } else if line.len() < super::log::MAX_LINE {
                line.push(byte);
            }
        }
    }
    if !line.is_empty() && log.push(&String::from_utf8_lossy(&line)) {
        header_tx.send_replace(log.header().cloned());
    }
    log
}

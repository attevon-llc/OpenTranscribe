//! The device thread's loops: no frame, and inside a built frame (module docs of
//! [`super`]).

use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::mpsc::Receiver;

use ot_engine_gpu::LoadError;

use super::{Command, Device, Exit, LinkError, Progress, Reply, Resident};
use crate::error::AsrError;
use crate::whisper::native::exec::{OnFault, reject};

/// Fails the batch of a command the thread never received.
pub(super) fn refuse(command: Command, why: &str) {
    if let Command::Admit { batch, .. } = command {
        reject(batch, &|| {
            AsrError::Backend(format!(
                "the Whisper device thread refused the batch: {why}"
            ))
        });
    }
}

/// The thread's loop while no frame is built.
pub(super) fn run(
    mut device: impl Device,
    rx: &Receiver<Command>,
    on_fault: &OnFault,
    progress: &Progress,
) {
    while let Ok(command) = rx.recv() {
        match command {
            Command::Load { budget, reply } => {
                let mut pending = Some(reply);
                let served = catch_unwind(AssertUnwindSafe(|| {
                    device.with_resident(budget, progress, &mut |exec| {
                        if let Some(r) = pending.take() {
                            let _ = r.send(Ok(exec.room()));
                        }
                        serve(rx, exec, on_fault)
                    })
                }));
                let failed = match served {
                    Ok(Ok(Exit::Unloaded(reply))) => {
                        let _ = reply.send(());
                        continue;
                    }
                    Ok(Ok(Exit::Stopped)) => return,
                    Ok(Err(reason)) => reason,
                    Err(_) => "the Whisper device thread panicked building or dropping the model"
                        .to_owned(),
                };
                match pending.take() {
                    // The caller may have given up waiting; it then reports the timeout itself.
                    Some(r) => {
                        let _ = r.send(Err(LoadError::Failed(failed)));
                    }
                    None => on_fault(&failed),
                }
            }
            Command::Admit { batch, reply } => {
                reject(batch, &|| {
                    AsrError::ModelMissing("the model is not resident".into())
                });
                let _ = reply.send(Err(LinkError::NotResident));
            }
            Command::Step { reply } => {
                let _ = reply.send(Err(LinkError::NotResident));
            }
            Command::Unload { reply } => {
                let _ = reply.send(());
            }
            Command::Stop => return,
        }
    }
}

/// The loop inside a built frame, until `Unload` or `Stop`.
fn serve(rx: &Receiver<Command>, exec: &mut dyn Resident, on_fault: &OnFault) -> Exit {
    let mut broken: Option<String> = None;
    while let Ok(command) = rx.recv() {
        match command {
            Command::Load { reply, .. } => {
                let _ = reply.send(Ok(exec.room()));
            }
            Command::Admit { batch, reply } => {
                let answer = match &broken {
                    Some(reason) => {
                        reject(batch, &|| AsrError::Backend(reason.clone()));
                        Err(LinkError::Broken(reason.clone()))
                    }
                    None => guarded(&mut broken, on_fault, exec, |e| e.admit(batch)),
                };
                let _ = reply.send(answer);
            }
            Command::Step { reply } => {
                let answer = match &broken {
                    Some(reason) => Err(LinkError::Broken(reason.clone())),
                    None => guarded(&mut broken, on_fault, exec, |e| {
                        e.step();
                    }),
                };
                let _ = reply.send(answer);
            }
            Command::Unload { reply } => return Exit::Unloaded(reply),
            Command::Stop => return Exit::Stopped,
        }
    }
    Exit::Stopped
}

/// Runs `call` on the executor; a panic breaks the residency and is reported once.
fn guarded(
    broken: &mut Option<String>,
    on_fault: &OnFault,
    exec: &mut dyn Resident,
    call: impl FnOnce(&mut dyn Resident),
) -> Result<Reply, LinkError> {
    if catch_unwind(AssertUnwindSafe(|| call(&mut *exec))).is_err() {
        let reason = "a command panicked on the Whisper device thread".to_owned();
        on_fault(&reason);
        *broken = Some(reason.clone());
        return Err(LinkError::Broken(reason));
    }
    Ok(Reply {
        busy: exec.busy(),
        room: exec.room(),
    })
}

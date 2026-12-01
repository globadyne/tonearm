// The web build has no native audio player: the phone-as-player feature is for
// the installed iPhone and Android apps only.
export const phonePlayerSupported = false;
export async function phonePlayerEnabled() { return false; }
export async function setPhonePlayerEnabled(_on: boolean) {}
export function registerPlaybackService() {}
export async function startPhonePlayer() {}
export function stopPhonePlayer(_stopAudio = true) {}

export async function syncRemote(_z: any) {}
export async function lockScreenEnabled() { return false; }
export async function setLockScreenEnabled(_on: boolean) {}

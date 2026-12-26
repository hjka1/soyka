# Security and privacy

Soyka works on your computer. There is no server, no account, no telemetry and no cloud recognition.

- **Recordings and transcripts never leave the computer.** Speech recognition, speaker separation and the recorder all run locally. "Copy with prompt" only puts text on the clipboard; where to paste it is up to you.
- **The network is used for downloads you ask for and for the update check.** Models come from Hugging Face and from the GitHub releases of sherpa-onnx, at fixed revisions, and every file is checked against a SHA-256 sum built into the program. The installer downloads Microsoft WebView2 if Windows does not have it. The Windows proxy settings are used for downloads.
- **Updates are signed.** At startup the program reads `latest.json` from the latest GitHub release; Settings → About turns this off. A new installer is downloaded and run only when you press the button, and only if its minisign signature matches the public key built into the program and names that same version.
- **Voice profiles identify people.** `voices/<name>.npy` holds numbers computed from a person's speech, by which later recordings are labelled. Keep them, like transcripts, out of shared folders, and delete a profile when the person asks: Settings → People.
- **The log stays with you.** `log.txt` in the data folder (Settings → Folders) records what was recognised and any errors. It contains names of recordings and people, so read it through before attaching it to an issue.
- **The player's local server.** The window plays recordings through a server on 127.0.0.1 with a random address, reachable only from this computer.
- **No shell.** FFmpeg is started with a list of arguments, never through a command line put together from file names or text.

Installers are built by GitHub Actions from this repository. They are not signed yet, see the [code signing policy](README.md#code-signing-policy). GitHub shows the SHA-256 sum of each file on the release page.

## Reporting a vulnerability

Open a GitHub issue. If the problem exposes other people's recordings or voices, do not put the details there: write that you have found a vulnerability, or use the contact in the maintainer's GitHub profile, and give a few days before publishing it. Please include the version of Soyka, the version of Windows and the steps to reproduce.

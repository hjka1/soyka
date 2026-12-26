; Обновление поверх 0.2.0: прежнему движку Whisper нужны были эти библиотеки, теперь они лишние
!macro NSIS_HOOK_POSTINSTALL
  Delete "$INSTDIR\soyka_whisper.dll"
  Delete "$INSTDIR\vcomp140.dll"
!macroend

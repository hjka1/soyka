; Обновление поверх 0.2.0: эти библиотеки больше не нужны
!macro NSIS_HOOK_POSTINSTALL
  Delete "$INSTDIR\soyka_whisper.dll"
  Delete "$INSTDIR\vcomp140.dll"
!macroend

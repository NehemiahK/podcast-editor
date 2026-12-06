#!/bin/bash
#
# Double-click this file to set up Podcast Editor.
#
# macOS runs a .command file in Terminal when you double-click it, which is
# the only way to start an installer without asking someone to type anything.
# Everything it does is in install.sh next to it; this wrapper exists to make
# the window readable and to leave it open when something goes wrong, because
# a Terminal window that vanishes takes the error message with it.

cd "$(dirname "${BASH_SOURCE[0]}")" || exit 1

# A folder downloaded from the internet is quarantined by macOS, and the flag
# is inherited by every file inside it. Clearing it here means the app this
# builds will open normally afterwards.
xattr -dr com.apple.quarantine . 2>/dev/null

clear
cat <<'INTRO'

  Podcast Editor
  ==============

  This sets up the app. It takes about ten minutes, most of that
  downloading the speech model, and it needs an internet connection.

  There is nothing to install first and nothing to type. It brings
  everything it needs with it.

  You can stop it at any time with Control-C and run it again later --
  it picks up where it left off.

INTRO

printf "  Press Return to start, or close this window to cancel. "
read -r _

chmod +x install.sh 2>/dev/null
if ./install.sh "$@"; then
    cat <<'DONE'

  ----------------------------------------------------------------

  Done. Open "Podcast Editor" from Spotlight:
  press Command-Space, type the name, press Return.

  The app has been installed properly, so you can now delete the
  folder you downloaded, and this window.

DONE
else
    cat <<'FAILED'

  ----------------------------------------------------------------

  That did not finish. The reason is in the messages above.

  Most often it is one of these:
    - no internet connection
    - Homebrew is not installed, and the message says what to paste
    - the download was interrupted; running this again usually fixes it

  Leave this window open and send a photo of it to whoever sent you
  this folder.

FAILED
fi

printf "  Press Return to close. "
read -r _

Munin Code
==========

Munin Code is Qwen Code (Apache-2.0, https://github.com/QwenLM/qwen-code),
unmodified, configured for {{$name := env "MUNIN_PRODUCT_NAME" | trim | default "Munin"}}{{$name}}.

The program in app/<version>/qwen-code/ is the official Qwen Code release
archive, copied from upstream and checked against upstream's SHA256SUMS. Its
license is in app/<version>/qwen-code/LICENSE. {{$name}} only adds settings
(home/settings.json: the {{$name}} model, the banner, update and statistics
switches) and the small munin-code command that starts it. {{$name}} is not
affiliated with or endorsed by the Qwen team.

What is in this folder
----------------------

  app/<version>/   the Qwen Code program (with its own Node.js)
  home/            Qwen Code's settings and history for Munin Code (QWEN_HOME)
  key              this computer's {{$name}} API key (keep it private)
  state.json       installed version and the last update check
  README.txt       this file

Commands
--------

  munin-code                start in the current folder
  munin-code update         install the newest approved version now
  munin-code version        show the installed version
  munin-code uninstall      remove Munin Code from this computer

Munin Code checks for a newer approved version once a day and asks before
updating. Updates keep your API key and settings.

The API key is named "Munin Code (<computer name>)" in {{$name}} > Settings >
API & tools > Your keys. Revoke it there if this computer is lost or after uninstalling.

# 1) gdb without root: fetch the .debs and unpack them locally

Moved verbatim from the repository root `AGENTS.md` (section S111).
Edit here when the rule changes; the root file links to this page.

<a id="S111"></a>

# 1) gdb without root: fetch the .debs and unpack them locally
mkdir -p /tmp/gdbdl && cd /tmp/gdbdl
for p in gdb libbabeltrace1 libdebuginfod1 libsource-highlight4v5 libmpfr6 \
         libipt2 libxxhash0 libexpat1 liblzma5 libzstd1 libpython3.10 \
         libboost-regex1.74.0; do apt-get download $p; done
for d in *.deb; do dpkg -x "$d" /tmp/gdbroot; done
export LD_LIBRARY_PATH=/tmp/gdbroot/usr/lib/x86_64-linux-gnu:/tmp/gdbroot/lib/x86_64-linux-gnu
/tmp/gdbroot/usr/bin/gdb --version      # 12.1, no root needed


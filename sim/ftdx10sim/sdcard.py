"""A host directory presented as an SD card.

`DirectoryCard(path)` builds a FAT image holding the directory's files (with
mkfs.fat and mtools), hands it to the SD card model, and after the radio has
written to the card copies files back out into the directory.  Files are only
ever added or replaced on the host, never deleted.  Changes made to the
directory while the radio is running are not seen until `reload()`, which is
what re-inserting the card does.
"""
import os
import shutil
import subprocess
import tempfile
import time

from .sdhi import SDCard


class DirectoryCard:
    def __init__(self, path, size_mb=64, sync_delay=1.5):
        self.path = os.path.abspath(path)
        self.size_mb = size_mb
        self.sync_delay = sync_delay            # real seconds of quiet before copying back
        self.image_path = None
        self.card = None
        self._dirty_since = None
        self.synced = 0
        for tool in ("mkfs.fat", "mcopy"):
            if not shutil.which(tool):
                raise RuntimeError(f"{tool} not found (`nix develop` provides dosfstools and mtools)")
        os.makedirs(self.path, exist_ok=True)
        self.reload()

    def reload(self):
        """(Re)build the image from the directory and return a fresh card."""
        if self.image_path:
            os.unlink(self.image_path)
        fd, self.image_path = tempfile.mkstemp(prefix="ftdx10-sd-", suffix=".img")
        os.close(fd)
        os.unlink(self.image_path)
        subprocess.run(["mkfs.fat", "-F", "32", "-n", "FTDX10", "-C", self.image_path, str(self.size_mb * 1024)],
                       check=True, stdout=subprocess.DEVNULL)
        # desktop clutter (.DS_Store, __MACOSX, ...) stays off the card
        entries = [os.path.join(self.path, n) for n in sorted(os.listdir(self.path))
                   if not n.startswith(".") and n != "__MACOSX"]
        if entries:
            subprocess.run(["mcopy", "-s", "-Q", "-i", self.image_path] + entries + ["::/"], check=True)
        self.image = bytearray(open(self.image_path, "rb").read())
        self.card = SDCard(self.image)
        self.card.on_write = self._wrote
        self._dirty_since = None
        return self.card

    def _wrote(self):
        self._dirty_since = time.time()

    def poll(self):
        """Call now and then: copies the card's files back once writing has settled."""
        if self._dirty_since is None or time.time() - self._dirty_since < self.sync_delay:
            return False
        self._dirty_since = None
        self.sync()
        return True

    def sync(self):
        with open(self.image_path, "wb") as f:
            f.write(self.image)
        with tempfile.TemporaryDirectory(prefix="ftdx10-sd-") as tmp:
            r = subprocess.run(["mcopy", "-s", "-n", "-Q", "-i", self.image_path, "::/", tmp],
                               stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            if r.returncode:
                return                              # mid-update file system; try again after the next write
            for root, _, files in os.walk(tmp):
                rel = os.path.relpath(root, tmp)
                os.makedirs(os.path.join(self.path, rel), exist_ok=True)
                for name in files:
                    src, dst = os.path.join(root, name), os.path.join(self.path, rel, name)
                    if not os.path.exists(dst) or open(src, "rb").read() != open(dst, "rb").read():
                        shutil.copyfile(src, dst)
                        self.synced += 1

    def files(self):
        """Relative paths and sizes of what is in the directory now."""
        out = []
        for root, dirs, files in os.walk(self.path):
            dirs[:] = sorted(x for x in dirs if not x.startswith(".") and x != "__MACOSX")
            for name in sorted(files):
                if not name.startswith("."):
                    full = os.path.join(root, name)
                    out.append((os.path.relpath(full, self.path), os.path.getsize(full)))
        return out

    def close(self):
        if self._dirty_since is not None:
            self.sync()
        if self.image_path and os.path.exists(self.image_path):
            os.unlink(self.image_path)

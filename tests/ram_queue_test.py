"""The queue in memory: order, room, and automatic sizes."""
import os, sys, tempfile, time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("TONEARM_DATA", tempfile.mkdtemp())
from server import config, prefetch

prefetch.SETTLE = 0.6
d = tempfile.mkdtemp()
files = []
for i in range(30):
    p = os.path.join(d, f"{i:02}.flac")
    open(p, "wb").write(bytes([i]) * 1_000_000)
    files.append(p)


def held(c):
    return sorted(files.index(p) for p in c.items)


def until(fn, s=5):
    t = time.time()
    while time.time() - t < s:
        if fn():
            return True
        time.sleep(0.02)
    return False


looked = []
def entry(i):
    return (i, lambda: (looked.append(i), files[i])[1])


c = prefetch.FileCache(0); c.limit = 10_000_000
c.want("a", [entry(i) for i in range(20)])
assert until(lambda: held(c) == [0, 1, 2]), held(c)
time.sleep(0.2); assert held(c) == [0, 1, 2], "the rest waits until you've listened a little"
assert until(lambda: held(c) == list(range(10))), held(c)
time.sleep(0.3); assert held(c) == list(range(10)), "never drops a sooner track for a later one"

# the queue moves on: played tracks make room for the next ones, the held ones stay
c.want("a", [entry(i) for i in range(3, 20)])
assert until(lambda: held(c) == list(range(3, 13))), held(c)

# another zone starts: its current track beats this one's distant tracks
c.want("b", [entry(i) for i in range(25, 28)])
assert until(lambda: held(c) == [3, 4, 5, 6, 7, 8, 9, 25, 26, 27]), held(c)
assert c.get(files[25]) == bytes([25]) * 1_000_000

# a file that changed on disk isn't served from memory
open(files[3], "wb").write(b"new"); os.utime(files[3], (1, 1))
assert c.get(files[3]) is None

# a file bigger than half the allowance streams from disk, and doesn't stop the others
big = os.path.join(d, "big.wav"); open(big, "wb").write(b"0" * 6_000_000)
c.forget("a"); c.forget("b"); c.want("a", [big, files[14]])
assert until(lambda: files[14] in c.items) and big not in c.items
assert c.size == sum(len(v[1]) for v in c.items.values()) <= c.limit

assert config.auto_ram_cache_mb(100_000) == 25_000 and config.auto_ram_cache_mb(200_000) == 32768
assert config.auto_ram_cache_mb(600) == 256 and config.auto_ram_cache_mb(None) == 2048
os.environ["X_T"] = "auto"; assert config._env_number("X_T", 7) == 7
os.environ["X_T"] = "4096"; assert config._env_number("X_T", 7) == 4096
print("free", config.free_memory_mb(), "ram", config.RAM_CACHE_MB, "scan", config.SCAN_WORKERS, "analysis", config.ANALYSIS_WORKERS)
print("ok")

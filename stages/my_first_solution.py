# My first solution to the 7 CodeCrafters stages (init, cat-file, hash-object, ls-tree, write-tree,
# commit-tree, clone), kept as it was. codehunter in ../app replaces it. Run:  python stages/my_first_solution.py init
import sys
import os
import zlib
import hashlib
import struct
import urllib.request


def write_git_object(git_dir, obj_type, content):
    header = f"{obj_type} {len(content)}\x00".encode("utf-8")
    store = header + content
    sha_hex = hashlib.sha1(store).hexdigest()
    raw_sha = hashlib.sha1(store).digest()

    obj_dir = os.path.join(git_dir, "objects", sha_hex[:2])
    os.makedirs(obj_dir, exist_ok=True)
    obj_path = os.path.join(obj_dir, sha_hex[2:])
    if not os.path.exists(obj_path):
        with open(obj_path, "wb") as f:
            f.write(zlib.compress(store))

    return sha_hex, raw_sha


def read_git_object(git_dir, sha_hex):
    obj_path = os.path.join(git_dir, "objects", sha_hex[:2], sha_hex[2:])
    with open(obj_path, "rb") as f:
        decompressed = zlib.decompress(f.read())
    header, content = decompressed.split(b"\x00", maxsplit=1)
    obj_type = header.decode("utf-8").split(" ")[0]
    return obj_type, content


def write_tree(directory=".", git_dir=".git"):
    entries = []
    # Git sorts directory entries as if their name ends with '/'
    names = sorted(
        [n for n in os.listdir(directory) if n != ".git"],
        key=lambda n: n + "/" if os.path.isdir(os.path.join(directory, n)) else n,
    )

    for name in names:
        full_path = os.path.join(directory, name)
        if os.path.isdir(full_path):
            mode = "40000"
            raw_sha = write_tree(full_path, git_dir)
        else:
            mode = "100755" if (os.stat(full_path).st_mode & 0o111) else "100644"
            with open(full_path, "rb") as f:
                content = f.read()
            _, raw_sha = write_git_object(git_dir, "blob", content)

        entries.append(f"{mode} {name}\x00".encode("utf-8") + raw_sha)

    tree_content = b"".join(entries)
    _, tree_raw_sha = write_git_object(git_dir, "tree", tree_content)
    return tree_raw_sha


def read_varint(data, pos):
    val = 0
    shift = 0
    while True:
        b = data[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            break
        shift += 7
    return val, pos


def apply_delta(base_data, delta_data):
    pos = 0
    _, pos = read_varint(delta_data, pos)  # source size
    target_size, pos = read_varint(delta_data, pos)

    out = bytearray()
    while pos < len(delta_data):
        cmd = delta_data[pos]
        pos += 1
        if cmd & 0x80:
            cp_off = 0
            cp_size = 0
            if cmd & 0x01:
                cp_off |= delta_data[pos]
                pos += 1
            if cmd & 0x02:
                cp_off |= delta_data[pos] << 8
                pos += 1
            if cmd & 0x04:
                cp_off |= delta_data[pos] << 16
                pos += 1
            if cmd & 0x08:
                cp_off |= delta_data[pos] << 24
                pos += 1
            if cmd & 0x10:
                cp_size |= delta_data[pos]
                pos += 1
            if cmd & 0x20:
                cp_size |= delta_data[pos] << 8
                pos += 1
            if cmd & 0x40:
                cp_size |= delta_data[pos] << 16
                pos += 1
            if cp_size == 0:
                cp_size = 0x10000
            out.extend(base_data[cp_off : cp_off + cp_size])
        elif cmd > 0:
            out.extend(delta_data[pos : pos + cmd])
            pos += cmd
        else:
            raise RuntimeError("Invalid delta instruction 0")

    assert len(out) == target_size
    return bytes(out)


def checkout_tree(git_dir, tree_sha, target_dir):
    os.makedirs(target_dir, exist_ok=True)
    _, data = read_git_object(git_dir, tree_sha)
    i = 0
    while i < len(data):
        null_idx = data.index(b"\x00", i)
        mode, name = data[i:null_idx].decode("utf-8").split(" ", 1)
        entry_sha = data[null_idx + 1 : null_idx + 21].hex()
        i = null_idx + 21

        entry_path = os.path.join(target_dir, name)
        if mode == "40000":
            checkout_tree(git_dir, entry_sha, entry_path)
        else:
            _, blob_data = read_git_object(git_dir, entry_sha)
            with open(entry_path, "wb") as f:
                f.write(blob_data)
            if mode == "100755":
                os.chmod(entry_path, 0o755)


def clone_repo(repo_url, target_dir):
    repo_url = repo_url.rstrip("/")
    os.makedirs(target_dir, exist_ok=True)
    git_dir = os.path.join(target_dir, ".git")
    os.makedirs(os.path.join(git_dir, "objects"), exist_ok=True)
    os.makedirs(os.path.join(git_dir, "refs", "heads"), exist_ok=True)

    # 1. Discover refs via Smart HTTP
    info_url = f"{repo_url}/info/refs?service=git-upload-pack"
    with urllib.request.urlopen(info_url) as resp:
        refs_raw = resp.read()

    refs = {}
    pos = 0
    while pos < len(refs_raw):
        pkt_len = int(refs_raw[pos : pos + 4], 16)
        if pkt_len == 0:
            pos += 4
            continue
        payload = refs_raw[pos + 4 : pos + pkt_len]
        pos += pkt_len
        if payload.startswith(b"#"):
            continue
        if b"\x00" in payload:
            payload = payload.split(b"\x00", 1)[0]
        line = payload.decode("utf-8").strip()
        if line:
            sha, ref_name = line.split(" ", 1)
            refs[ref_name] = sha

    head_sha = refs["HEAD"]
    head_ref = "refs/heads/main"
    for ref_name, sha in refs.items():
        if ref_name.startswith("refs/heads/") and sha == head_sha:
            head_ref = ref_name
            break

    with open(os.path.join(git_dir, "HEAD"), "w") as f:
        f.write(f"ref: {head_ref}\n")
    ref_file_path = os.path.join(git_dir, *head_ref.split("/"))
    os.makedirs(os.path.dirname(ref_file_path), exist_ok=True)
    with open(ref_file_path, "w") as f:
        f.write(f"{head_sha}\n")

    # 2. Request packfile
    want_pkt = f"want {head_sha}\n".encode("utf-8")
    want_line = f"{len(want_pkt) + 4:04x}".encode("utf-8") + want_pkt
    req_body = want_line + b"00000009done\n"

    req = urllib.request.Request(
        f"{repo_url}/git-upload-pack",
        data=req_body,
        headers={"Content-Type": "application/x-git-upload-pack-request"},
    )
    with urllib.request.urlopen(req) as resp:
        pack_resp = resp.read()

    pack_start = pack_resp.index(b"PACK")
    pack = pack_resp[pack_start:]
    _, num_objects = struct.unpack(">II", pack[4:12])

    # 3. Unpack objects and resolve deltas
    type_map = {1: "commit", 2: "tree", 3: "blob", 4: "tag"}
    objects_by_sha = {}
    objects_by_offset = {}
    pending_deltas = []

    mv = memoryview(pack)
    offset = 12
    for _ in range(num_objects):
        entry_offset = offset
        c = pack[offset]
        offset += 1
        obj_type = (c >> 4) & 0x07
        size = c & 0x0F
        shift = 4
        while c & 0x80:
            c = pack[offset]
            offset += 1
            size |= (c & 0x7F) << shift
            shift += 7

        base_offset = None
        base_sha = None
        if obj_type == 6:  # OBJ_OFS_DELTA
            c = pack[offset]
            offset += 1
            rel = c & 0x7F
            while c & 0x80:
                c = pack[offset]
                offset += 1
                rel = ((rel + 1) << 7) | (c & 0x7F)
            base_offset = entry_offset - rel
        elif obj_type == 7:  # OBJ_REF_DELTA
            base_sha = pack[offset : offset + 20].hex()
            offset += 20

        decomp = zlib.decompressobj()
        raw_data = decomp.decompress(mv[offset:])
        offset += len(mv[offset:]) - len(decomp.unused_data)

        if obj_type in type_map:
            t_name = type_map[obj_type]
            sha_hex, _ = write_git_object(git_dir, t_name, raw_data)
            objects_by_sha[sha_hex] = (t_name, raw_data)
            objects_by_offset[entry_offset] = (t_name, raw_data)
        elif obj_type == 6:
            t_name, base_data = objects_by_offset[base_offset]
            resolved = apply_delta(base_data, raw_data)
            sha_hex, _ = write_git_object(git_dir, t_name, resolved)
            objects_by_sha[sha_hex] = (t_name, resolved)
            objects_by_offset[entry_offset] = (t_name, resolved)
        elif obj_type == 7:
            if base_sha in objects_by_sha:
                t_name, base_data = objects_by_sha[base_sha]
                resolved = apply_delta(base_data, raw_data)
                sha_hex, _ = write_git_object(git_dir, t_name, resolved)
                objects_by_sha[sha_hex] = (t_name, resolved)
                objects_by_offset[entry_offset] = (t_name, resolved)
            else:
                pending_deltas.append((entry_offset, base_sha, raw_data))

    while pending_deltas:
        still_pending = []
        for entry_offset, base_sha, raw_data in pending_deltas:
            if base_sha in objects_by_sha:
                t_name, base_data = objects_by_sha[base_sha]
                resolved = apply_delta(base_data, raw_data)
                sha_hex, _ = write_git_object(git_dir, t_name, resolved)
                objects_by_sha[sha_hex] = (t_name, resolved)
                objects_by_offset[entry_offset] = (t_name, resolved)
            else:
                still_pending.append((entry_offset, base_sha, raw_data))
        pending_deltas = still_pending

    # 4. Checkout working directory from HEAD commit's root tree
    _, commit_data = read_git_object(git_dir, head_sha)
    root_tree_sha = None
    for line in commit_data.decode("utf-8").splitlines():
        if line.startswith("tree "):
            root_tree_sha = line.split(" ", 1)[1]
            break

    checkout_tree(git_dir, root_tree_sha, target_dir)


def main():
    command = sys.argv[1]

    if command == "init":
        os.mkdir(".git")
        os.mkdir(".git/objects")
        os.mkdir(".git/refs")
        with open(".git/HEAD", "w") as f:
            f.write("ref: refs/heads/main\n")
        print("Initialized git directory")

    elif command == "cat-file":
        if sys.argv[2] == "-p":
            blob_sha = sys.argv[3]
            _, content = read_git_object(".git", blob_sha)
            sys.stdout.buffer.write(content)

    elif command == "hash-object":
        write_object = sys.argv[2] == "-w"
        file_path = sys.argv[3] if write_object else sys.argv[2]
        with open(file_path, "rb") as f:
            content = f.read()

        if write_object:
            sha1, _ = write_git_object(".git", "blob", content)
        else:
            header = f"blob {len(content)}\x00".encode("utf-8")
            sha1 = hashlib.sha1(header + content).hexdigest()
        print(sha1)

    elif command == "ls-tree":
        name_only = "--name-only" in sys.argv
        tree_sha = sys.argv[-1]
        _, data = read_git_object(".git", tree_sha)

        i = 0
        while i < len(data):
            null_idx = data.index(b"\x00", i)
            mode, name = data[i:null_idx].decode("utf-8").split(" ", 1)
            entry_sha = data[null_idx + 1 : null_idx + 21].hex()
            i = null_idx + 21

            if name_only:
                print(name)
            else:
                obj_type = "tree" if mode == "40000" else "blob"
                print(f"{mode.zfill(6)} {obj_type} {entry_sha}\t{name}")

    elif command == "write-tree":
        raw_sha = write_tree(".", ".git")
        print(raw_sha.hex())

    elif command == "commit-tree":
        tree_sha = sys.argv[2]
        parent_sha = None
        message = ""

        i = 3
        while i < len(sys.argv):
            if sys.argv[i] == "-p":
                parent_sha = sys.argv[i + 1]
                i += 2
            elif sys.argv[i] == "-m":
                message = sys.argv[i + 1]
                i += 2
            else:
                i += 1

        lines = [f"tree {tree_sha}"]
        if parent_sha:
            lines.append(f"parent {parent_sha}")
        lines.append("author John Doe <john@example.com> 1234567890 +0000")
        lines.append("committer John Doe <john@example.com> 1234567890 +0000")
        lines.append("")
        lines.append(message)

        body = ("\n".join(lines) + "\n").encode("utf-8")
        commit_sha, _ = write_git_object(".git", "commit", body)
        print(commit_sha)

    elif command == "clone":
        repo_url = sys.argv[2]
        target_dir = sys.argv[3]
        clone_repo(repo_url, target_dir)

    else:
        raise RuntimeError(f"Unknown command #{command}")


if __name__ == "__main__":
    main()
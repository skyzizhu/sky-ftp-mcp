"""Single-file Windows entry point. Route by arguments, never by executable name."""
import sys


def main():
    if sys.argv[1:] in ([], ["--setup"], ["--self-test"]):
        from ftp_mcp.setup import main as setup
        return setup()
    if sys.argv[1:] in (["--notices"], ["--guide"]):
        from pathlib import Path
        sys.stdout.reconfigure(encoding="utf-8")
        name = "ThirdPartyNotices.txt" if sys.argv[1]=="--notices" else "快速上手.txt"
        resource = Path(__file__).with_name(name)
        if not resource.exists() and name=="ThirdPartyNotices.txt":
            from release import notices
            print(notices())
        else:
            print(resource.read_text("utf-8-sig"))
        return
    from ftp_mcp.server import main as serve
    if getattr(sys,"frozen",False) and "--mcp" in sys.argv:
        # The SDK wraps the underlying buffers and can close them at EOF.
        # Give it dedicated descriptors so the bootloader can flush the originals.
        import os
        stdin,stdout = sys.stdin,sys.stdout
        with os.fdopen(os.dup(stdin.fileno()),"r",encoding="utf8") as reader, \
             os.fdopen(os.dup(stdout.fileno()),"w",encoding="utf8") as writer:
            sys.stdin,sys.stdout = reader,writer
            try:
                return serve()
            finally:
                sys.stdin,sys.stdout = stdin,stdout
    return serve()


if __name__=="__main__":
    main()

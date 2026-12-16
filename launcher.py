import sys
from pathlib import Path
if __name__ == "__main__":
    if Path(sys.executable).stem.lower() in {"cc team ftp","teamftp-setup"}:
        from ftp_mcp.setup import main
    else:
        from ftp_mcp.server import main
    main()

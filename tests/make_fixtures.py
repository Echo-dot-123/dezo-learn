"""生成提交到仓库的合成样例：python -m tests.make_fixtures"""
from pathlib import Path

from tests import factories as f

OUT = Path(__file__).parent / "fixtures"


def main() -> None:
    OUT.mkdir(exist_ok=True)
    (OUT / "sample.docx").write_bytes(f.make_docx())
    (OUT / "sample.pdf").write_bytes(f.make_pdf(title="Synthetic Test Document"))
    (OUT / "scanned.pdf").write_bytes(f.make_scanned_pdf())
    (OUT / "encrypted.pdf").write_bytes(f.make_encrypted_pdf())
    (OUT / "sample.md").write_bytes(f.make_markdown_bytes())
    (OUT / "pic-a.png").write_bytes(f.make_png((80, 60)))
    (OUT / "README.md").write_text(
        "# 测试夹具\n\n全部为程序生成的合成样例，不含真实文档内容。\n"
        "重新生成：`python -m tests.make_fixtures`。`encrypted.pdf` 的密码仅用于测试。\n",
        encoding="utf-8",
    )
    print("fixtures written to", OUT)


if __name__ == "__main__":
    main()

import argparse
import csv
import os
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import pdfplumber
import requests


GRAPHQL_URL = "https://apibni.reporting2you.com/graphql"

LOGIN_QUERY = """
mutation UserLogin($email: String!, $password: String!) {
  login(email: $email, password: $password) {
    id
    email
    token
  }
}
"""

LOGIN_VARIABLES_QUERY = """
query GetLoginVariables($email: String!) {
  loginVariables(email: $email) {
    country
    email
    fullName
    idRegion
    memberGroup
    memberIdRegion
    memberRole
    perfil
  }
}
"""

REPORTS_QUERY = """
query GetReports($email: String!, $country: String, $regionId: String, $history: Boolean!) {
  reports(input: { email: $email, country: $country, regionId: $regionId, history: $history }) {
    dh
    e_subject
    idRegiao
    pais
    regiao
    reportToken
    sPath
    downloadUrl
  }
}
"""

TLM_DETAILS_QUERY = """
query GetTlmHowToImprove($id: String!, $language: String!) {
  tlmHowToImprove(input: { id: $id, language: $language }) {
    absenceDates
    anomes
    attendanceFormula
    displayOrder
    grupo
    howToImprove
    idRegiao
    kpi
    kpi_Chave
    kpi_Cor
    kpi_Now_Cor
    kpi_Now_Pts
    kpi_Now_Qnt
    kpi_Pts
    kpi_Qnt
    kpi_ToMax_Cor
    kpi_ToMax_Pts
    kpi_ToMax_Qnt
    kpi_ToNext_Cor
    kpi_ToNext_Pts
    kpi_ToNext_Qnt
    lastPalms
    lastPalmsText
    membro
    now_Cor
    now_Pts
    regiao
    tem_Mecanismos
    titulo
    total_Cor
    total_Pts
  }
}
"""

REPORT_VALUE_COLUMNS = [
    "P",
    "A",
    "A_pts",
    "L",
    "L_pts",
    "M",
    "S",
    "RD",
    "RD_pts",
    "RR",
    "1-2-1",
    "1-2-1_pts",
    "C",
    "C_pts",
    "V",
    "V_pts",
    "UE",
    "UE_pts",
    "OPNF(R$)",
    "OPNF(R$)_pts",
    "Pts",
]

CSV_COLUMNS = [
    "report_file",
    "page",
    "#",
    "Membros",
    "tlm_id",
    "tlm_url",
    *REPORT_VALUE_COLUMNS,
]

DETAIL_COLUMNS = [
    "tlm_id",
    "rank",
    "member",
    "anomes",
    "region_id",
    "region",
    "group",
    "report_title",
    "last_palms_label",
    "last_palms",
    "total_points",
    "total_color",
    "now_points",
    "now_color",
    "display_order",
    "kpi_key",
    "kpi",
    "kpi_value",
    "kpi_points",
    "kpi_color",
    "current_value",
    "current_points",
    "current_color",
    "to_next_value",
    "to_next_points",
    "to_next_color",
    "to_max_value",
    "to_max_points",
    "to_max_color",
    "absence_dates",
    "attendance_formula",
    "has_mechanisms",
    "how_to_improve",
]


@dataclass
class BniReport:
    received_at: str
    subject: str
    region_id: str
    country: str
    region: str
    source_path: str
    download_url: str

    @property
    def filename(self) -> str:
        return unquote(Path(self.source_path.replace("\\", "/")).name)


class BniClient:
    def __init__(self, email: str, password: str) -> None:
        self.email = email
        self.password = password
        self.session = requests.Session()
        self.token: str | None = None

    def graphql(self, query: str, variables: dict[str, Any], authenticated: bool = True) -> dict[str, Any]:
        headers = {}
        if authenticated:
            if not self.token:
                raise RuntimeError("Login ainda nao foi realizado.")
            headers["Authorization"] = f"Bearer {self.token}"

        response = self.session.post(
            GRAPHQL_URL,
            json={"query": query, "variables": variables},
            headers=headers,
            timeout=60,
        )
        response.raise_for_status()
        payload = response.json()
        if payload.get("errors"):
            raise RuntimeError(payload["errors"])
        return payload["data"]

    def login(self) -> dict[str, Any]:
        data = self.graphql(
            LOGIN_QUERY,
            {"email": self.email, "password": self.password},
            authenticated=False,
        )
        self.token = data["login"]["token"]
        return data["login"]

    def get_login_variables(self) -> dict[str, Any]:
        return self.graphql(LOGIN_VARIABLES_QUERY, {"email": self.email})["loginVariables"]

    def get_reports(self, country: str, region_id: str, history: bool = False) -> list[BniReport]:
        data = self.graphql(
            REPORTS_QUERY,
            {
                "email": self.email,
                "country": country,
                "regionId": region_id,
                "history": history,
            },
        )
        reports = data["reports"] or []
        return [
            BniReport(
                received_at=item["dh"],
                subject=item["e_subject"],
                region_id=item["idRegiao"],
                country=item["pais"],
                region=item["regiao"],
                source_path=item["sPath"],
                download_url=item["downloadUrl"],
            )
            for item in reports
        ]

    def get_tlm_details(self, tlm_id: str, language: str = "pt-br") -> list[dict[str, Any]]:
        return self.graphql(
            TLM_DETAILS_QUERY,
            {"id": str(tlm_id), "language": language},
        )["tlmHowToImprove"]

    def download_report(self, report: BniReport, output_dir: Path) -> Path:
        if not self.token:
            raise RuntimeError("Login ainda nao foi realizado.")

        output_dir.mkdir(parents=True, exist_ok=True)
        output_path = output_dir / report.filename
        response = self.session.get(
            report.download_url,
            headers={"Authorization": f"Bearer {self.token}"},
            timeout=120,
        )
        response.raise_for_status()
        if not response.content.startswith(b"%PDF"):
            raise RuntimeError("O arquivo baixado nao parece ser um PDF.")
        output_path.write_bytes(response.content)
        return output_path


def split_member_row(line: str) -> dict[str, Any] | None:
    if not re.match(r"^\d+", line):
        return None

    tokens = line.split()
    if len(tokens) < len(REPORT_VALUE_COLUMNS) + 1:
        return None

    rank_and_first_name = tokens[0]
    match = re.match(r"^(\d+)(.+)$", rank_and_first_name)
    if not match:
        return None

    rank = int(match.group(1))
    first_name = match.group(2)
    metric_tokens = tokens[-len(REPORT_VALUE_COLUMNS) :]
    remaining_name_tokens = tokens[1 : -len(REPORT_VALUE_COLUMNS)]
    member = " ".join([first_name, *remaining_name_tokens]).strip()

    if not member:
        return None

    row: dict[str, Any] = {"#": rank, "Membros": member}
    row.update(dict(zip(REPORT_VALUE_COLUMNS, metric_tokens, strict=True)))
    return row


def page_tlm_links(page: Any) -> list[dict[str, str]]:
    links = []
    for annot in page.annots or []:
        uri = annot.get("uri") or ""
        match = re.search(r"[?/]id=([0-9]+)|/tlm/([0-9]+)", uri)
        if match:
            tlm_id = match.group(1) or match.group(2)
            links.append(
                {
                    "tlm_id": tlm_id,
                    "tlm_url": f"https://bni.reporting2you.com/tlm/{tlm_id}",
                }
            )
    return links


def parse_pdf_members(pdf_path: Path, pages: int = 2) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with pdfplumber.open(str(pdf_path)) as pdf:
        for page_number, page in enumerate(pdf.pages[:pages], start=1):
            text = page.extract_text() or ""
            links = page_tlm_links(page)
            page_rows = []
            for line in text.splitlines():
                row = split_member_row(line)
                if row:
                    row["report_file"] = pdf_path.name
                    row["page"] = page_number
                    page_rows.append(row)
            for row, link in zip(page_rows, links, strict=False):
                row.update(link)
            rows.extend(page_rows)
    return rows


def write_csv(rows: list[dict[str, Any]], output_path: Path) -> None:
    write_csv_with_columns(rows, output_path, CSV_COLUMNS)


def write_csv_with_columns(rows: list[dict[str, Any]], output_path: Path, columns: list[str]) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def write_sqlite(rows: list[dict[str, Any]], db_path: Path, table_name: str = "bni_report_members") -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    quoted_columns = [quote_sqlite_identifier(column) for column in CSV_COLUMNS]
    columns_sql = ", ".join([f"{column} TEXT" for column in quoted_columns])
    placeholders = ", ".join(["?"] * len(CSV_COLUMNS))
    column_names = ", ".join(quoted_columns)

    with sqlite3.connect(db_path) as conn:
        conn.execute(f"DROP TABLE IF EXISTS {table_name}")
        conn.execute(f"CREATE TABLE {table_name} ({columns_sql})")
        conn.executemany(
            f"INSERT INTO {table_name} ({column_names}) VALUES ({placeholders})",
            [[row.get(column) for column in CSV_COLUMNS] for row in rows],
        )


def quote_sqlite_identifier(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def build_detail_rows(client: BniClient, member_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    detail_rows: list[dict[str, Any]] = []
    for member_row in member_rows:
        tlm_id = member_row.get("tlm_id")
        if not tlm_id:
            continue
        for item in client.get_tlm_details(str(tlm_id)):
            detail_rows.append(
                {
                    "tlm_id": tlm_id,
                    "rank": member_row.get("#"),
                    "member": item.get("membro") or member_row.get("Membros"),
                    "anomes": item.get("anomes"),
                    "region_id": item.get("idRegiao"),
                    "region": item.get("regiao"),
                    "group": item.get("grupo"),
                    "report_title": item.get("titulo"),
                    "last_palms_label": item.get("lastPalmsText"),
                    "last_palms": item.get("lastPalms"),
                    "total_points": item.get("total_Pts"),
                    "total_color": item.get("total_Cor"),
                    "now_points": item.get("now_Pts"),
                    "now_color": item.get("now_Cor"),
                    "display_order": item.get("displayOrder"),
                    "kpi_key": item.get("kpi_Chave"),
                    "kpi": item.get("kpi"),
                    "kpi_value": item.get("kpi_Qnt"),
                    "kpi_points": item.get("kpi_Pts"),
                    "kpi_color": item.get("kpi_Cor"),
                    "current_value": item.get("kpi_Now_Qnt"),
                    "current_points": item.get("kpi_Now_Pts"),
                    "current_color": item.get("kpi_Now_Cor"),
                    "to_next_value": item.get("kpi_ToNext_Qnt"),
                    "to_next_points": item.get("kpi_ToNext_Pts"),
                    "to_next_color": item.get("kpi_ToNext_Cor"),
                    "to_max_value": item.get("kpi_ToMax_Qnt"),
                    "to_max_points": item.get("kpi_ToMax_Pts"),
                    "to_max_color": item.get("kpi_ToMax_Cor"),
                    "absence_dates": item.get("absenceDates"),
                    "attendance_formula": item.get("attendanceFormula"),
                    "has_mechanisms": item.get("tem_Mecanismos"),
                    "how_to_improve": item.get("howToImprove"),
                }
            )
    return detail_rows


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Baixa e tabula o relatorio BNI Reporting2You.")
    parser.add_argument("--email", default=os.getenv("BNI_EMAIL"), help="E-mail do Reporting2You.")
    parser.add_argument("--password", default=os.getenv("BNI_PASSWORD"), help="Senha do Reporting2You.")
    parser.add_argument("--pdf", type=Path, help="Usa um PDF ja baixado e pula o download.")
    parser.add_argument("--downloads-dir", type=Path, default=Path("downloads"))
    parser.add_argument("--output-csv", type=Path, default=Path("exports") / "bni_report_members.csv")
    parser.add_argument("--details-csv", type=Path, default=Path("exports") / "bni_member_details.csv")
    parser.add_argument("--db", type=Path, default=Path("porsche_rh.db"))
    parser.add_argument("--pages", type=int, default=2)
    parser.add_argument("--history", action="store_true", help="Busca historico em vez de apenas o ultimo relatorio.")
    parser.add_argument("--skip-details", action="store_true", help="Nao consulta as paginas internas dos membros.")
    return parser


def main() -> None:
    args = build_parser().parse_args()

    client = None
    if args.email and args.password:
        client = BniClient(args.email, args.password)
        client.login()

    if args.pdf:
        pdf_path = args.pdf
    else:
        if not client:
            raise SystemExit("Informe --email/--password ou defina BNI_EMAIL/BNI_PASSWORD.")

        login_variables = client.get_login_variables()
        country = login_variables["country"]
        region_id = login_variables["memberIdRegion"] or login_variables["idRegion"]
        reports = client.get_reports(country=country, region_id=region_id, history=args.history)
        if not reports:
            raise SystemExit("Nenhum relatorio encontrado.")
        latest_report = max(reports, key=lambda report: report.received_at)
        pdf_path = client.download_report(latest_report, args.downloads_dir)
        print(f"PDF baixado: {pdf_path}")

    rows = parse_pdf_members(pdf_path, pages=args.pages)
    if not rows:
        raise SystemExit("Nenhuma linha de membro foi encontrada nas paginas solicitadas.")

    write_csv(rows, args.output_csv)
    write_sqlite(rows, args.db)
    detail_rows = []
    if not args.skip_details:
        if not client:
            raise SystemExit("Informe credenciais para gerar o CSV de detalhes ou use --skip-details.")
        detail_rows = build_detail_rows(client, rows)
        write_csv_with_columns(detail_rows, args.details_csv, DETAIL_COLUMNS)
    print(f"Linhas tabuladas: {len(rows)}")
    print(f"CSV: {args.output_csv}")
    print(f"SQLite: {args.db} / tabela bni_report_members")
    if detail_rows:
        print(f"Linhas internas tabuladas: {len(detail_rows)}")
        print(f"CSV interno: {args.details_csv}")


if __name__ == "__main__":
    main()

"""Step 06 HTTP boundary: file/options -> Service -> JSON or attachment."""

import io
import json

from flask import Blueprint, current_app, jsonify, request, send_file

from src.api.schemas.invoicing import invoice_payload
from src.api.schemas.request import json_object, query_int, reject_unknown_fields
from src.errors import ValidationError
from src.factory import get_config, get_database, get_file_storage, get_recognizer
from src.services.invoicing.invoices import InvoiceService, UploadedFile
from src.services.purchasing.purchases import PurchaseService
from src.services.spreadsheets.service import SpreadsheetService, template
from src.services.intake.spreadsheets import IntakeSpreadsheetService

spreadsheets_bp = Blueprint("spreadsheets", __name__, url_prefix="/api")


def service() -> SpreadsheetService:
    app = current_app
    config = get_config(app)
    database = get_database(app)
    invoices = InvoiceService(database, file_storage=get_file_storage(app),
                              recognizer=get_recognizer(app), upload_max_bytes=config.upload_max_bytes)
    return SpreadsheetService(invoices, PurchaseService(database), max_bytes=config.upload_max_bytes)


def intake_service() -> IntakeSpreadsheetService:
    app = current_app
    return IntakeSpreadsheetService(get_database(app), get_file_storage(app),
                                    max_bytes=get_config(app).upload_max_bytes)


def _input():
    items = request.files.getlist("file")
    if len(items) != 1 or set(request.files) != {"file"}:
        raise ValidationError("请选择一个 CSV 或 XLSX 表格文件。", details={"field": "file"})
    if set(request.form) - {"options"} or len(request.form.getlist("options")) > 1:
        raise ValidationError("表格导入设置有误，请重新选择文件并重试。", details={"field": "options"})
    try:
        options = json.loads(request.form.get("options", "{}"))
    except (ValueError, TypeError) as exc:
        raise ValidationError("表格导入设置有误，请重新选择文件并重试。", details={"field": "options"}) from exc
    item = items[0]
    content = item.read(get_config(current_app).upload_max_bytes + 1)
    return UploadedFile(content, item.filename or "", item.mimetype), options


def _intake_input(*, allow_confirmation: bool = False):
    allowed = {"options", "confirm_duplicate"} if allow_confirmation else {"options"}
    if set(request.form) - allowed or any(len(request.form.getlist(k)) > 1 for k in allowed):
        raise ValidationError("表格导入设置有误。", details={"field": "options"})
    if len(request.files.getlist("file")) != 1 or set(request.files) != {"file"}:
        raise ValidationError("请选择一个 CSV 或 XLSX 表格文件。", details={"field": "file"})
    try:
        options = json.loads(request.form.get("options", "{}"))
    except (ValueError, TypeError) as exc:
        raise ValidationError("表格导入设置不是有效 JSON。", details={"field": "options"}) from exc
    confirmation = request.form.get("confirm_duplicate", "false")
    if confirmation not in ("true", "false"):
        raise ValidationError("confirm_duplicate 必须是 true 或 false。", details={"field": "confirm_duplicate"})
    item = request.files["file"]
    content = item.read(get_config(current_app).upload_max_bytes + 1)
    return UploadedFile(content, item.filename or "", item.mimetype), options, confirmation == "true"


@spreadsheets_bp.post("/intake-batches/<int:batch_id>/spreadsheets/preview")
def preview_intake_spreadsheet(batch_id: int):
    upload, options, _ = _intake_input()
    return jsonify(intake_service().preview(batch_id, upload, options,
        limit=query_int(request.args, "limit", 50), offset=query_int(request.args, "offset", 0))), 200


@spreadsheets_bp.post("/intake-batches/<int:batch_id>/spreadsheets")
def upload_intake_spreadsheet(batch_id: int):
    upload, options, confirmed = _intake_input(allow_confirmation=True)
    return jsonify(intake_service().upload(batch_id, upload, options,
                                           confirm_duplicate=confirmed)), 201


@spreadsheets_bp.get("/intake-batches/<int:batch_id>/spreadsheets/rows")
def intake_spreadsheet_rows(batch_id: int):
    return jsonify(intake_service().list_rows(batch_id,
        limit=query_int(request.args, "limit", 50), offset=query_int(request.args, "offset", 0)))


@spreadsheets_bp.get("/intake-batches/<int:batch_id>/spreadsheets/rows/<int:item_id>")
def intake_spreadsheet_row(batch_id: int, item_id: int):
    return jsonify(intake_service().get_row(batch_id, item_id))


@spreadsheets_bp.get("/intake-batches/<int:batch_id>/spreadsheets/groups")
def intake_spreadsheet_groups(batch_id: int):
    return jsonify({"groups": intake_service().groups(batch_id)})


@spreadsheets_bp.get("/intake-batches/<int:batch_id>/spreadsheets/<int:batch_file_id>")
def intake_spreadsheet_file(batch_id: int, batch_file_id: int):
    return jsonify(intake_service().get_file(batch_id, batch_file_id))


@spreadsheets_bp.get("/intake-batches/<int:batch_id>/spreadsheets/<int:batch_file_id>/original")
def intake_spreadsheet_original(batch_id: int, batch_file_id: int):
    key, name = intake_service().original(batch_id, batch_file_id)
    return send_file(get_file_storage(current_app).path_for(key), as_attachment=True, download_name=name)


def _download(content: bytes, extension: str, name: str):
    mime = "text/csv; charset=utf-8" if extension == "csv" else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    return send_file(io.BytesIO(content), mimetype=mime, as_attachment=True,
                     download_name=f"{name}.{extension}")


@spreadsheets_bp.post("/imports/preview")
def preview():
    upload, options = _input()
    return jsonify(service().preview(upload, options)), 200


@spreadsheets_bp.post("/imports")
def create_import():
    upload, options = _input()
    return jsonify(invoice_payload(service().create(upload, options))), 201


@spreadsheets_bp.get("/imports/template")
def get_template():
    extension = request.args.get("format", "xlsx")
    return _download(template(extension), extension, "purchase-import-template")


@spreadsheets_bp.post("/invoices/export")
def export():
    payload = json_object(request)
    reject_unknown_fields(payload, {"format", "invoice_ids"})
    extension = payload.get("format", "xlsx")
    content = service().export(extension, payload.get("invoice_ids"))
    return _download(content, extension, "purchase-ledger")


@spreadsheets_bp.post("/purchases/expense-export")
def export_expenses():
    """按类别费用导出（E04 版式）：两页工作簿，只有 XLSX。

    触发方式与采购清单导出不同——这里给的是**月份区间**而不是勾选单据：报表的价值
    就在跨月那几列（E04 原本是 Sep—Nov 三个月的月结），让人手工勾三个月的单据等于
    把工作量加回去。
    """
    payload = json_object(request)
    reject_unknown_fields(payload, {"format", "month_from", "month_to", "currency"})
    extension = payload.get("format", "xlsx")
    content = service().export_expenses(
        extension, payload.get("month_from"), payload.get("month_to"),
        payload.get("currency"),
    )
    return _download(content, extension, "expenses-by-category")


@spreadsheets_bp.post("/purchases/weekly-cost-export")
def export_weekly_costs():
    """每周食材 vs 杂货成本导出（E03 版式）：一页汇总，只有 XLSX。

    触发方式是**起止日期**（不是月份，也不是勾选单据）：E03 本来就是一张「这几周
    花了多少」的表，而周不按月对齐——给月份就得替人猜月初那半周算哪一边。区间会
    向外对齐到完整的自然周，真正导出的范围写在表头上。
    """
    payload = json_object(request)
    reject_unknown_fields(payload, {"format", "date_from", "date_to", "currency"})
    extension = payload.get("format", "xlsx")
    content = service().export_weekly_costs(
        extension, payload.get("date_from"), payload.get("date_to"),
        payload.get("currency"),
    )
    return _download(content, extension, "weekly-food-vs-supplies")

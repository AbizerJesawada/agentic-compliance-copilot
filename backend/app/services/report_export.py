import csv
from io import StringIO
from xml.sax.saxutils import escape


def _risk_export_fields(report: dict) -> tuple:
    # Older saved reports may contain a spurious zero/low for empty retrieval.
    if report.get("retrieved_chunk_count") == 0:
        return "insufficient_evidence", None, None, "No passages retrieved; risk not assessed."
    return (
        report.get("assessment_status") or ("provider_error" if report.get("llm_error") else "not_recorded"),
        report.get("risk_level"), report.get("risk_score"),
        report.get("assessment_message") or report.get("llm_error") or report.get("risk_summary", ""),
    )


def risk_report_to_csv(risk_reports: list[dict]) -> tuple[str, str]:
    output = StringIO()
    writer = csv.writer(output)

    writer.writerow(
        [
            "Query",
            "Assessment Status",
            "Risk Level",
            "Risk Score",
            "Signals Found",
            "Summary",
            "Recommendations",
            "Analyzed At",
        ]
    )

    for report_data in risk_reports:
        status, level, score, message = _risk_export_fields(report_data)
        writer.writerow(
            [
                report_data.get("query", ""),
                status,
                level,
                score,
                "; ".join(report_data.get("signals_found", [])),
                message,
                "; ".join(report_data.get("recommendations", [])),
                report_data.get("analyzed_at", ""),
            ]
        )

    return output.getvalue(), "text/csv"


def controls_to_csv(controls: list[dict]) -> tuple[str, str]:
    output = StringIO()
    writer = csv.writer(output)

    writer.writerow(
        [
            "Control Name",
            "Evidence",
            "Recommendation",
            "Status",
            "Source Query",
            "Created At",
        ]
    )

    for control in controls:
        writer.writerow(
            [
                control.get("control_name", ""),
                control.get("evidence", ""),
                control.get("recommendation", ""),
                control.get("status", ""),
                control.get("discovered_from_query", ""),
                control.get("created_at", ""),
            ]
        )

    return output.getvalue(), "text/csv"


def risk_report_to_pdf(risk_reports: list[dict]) -> tuple[bytes, str]:
    try:
        from reportlab.lib.pagesizes import letter
        from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
        from reportlab.lib.units import inch
        from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer
    except ImportError:
        raise RuntimeError(
            "reportlab is not installed. Install it with: "
            "pip install reportlab"
        )

    from io import BytesIO

    buffer = BytesIO()
    document = SimpleDocTemplate(
        buffer,
        pagesize=letter,
        rightMargin=0.75 * inch,
        leftMargin=0.75 * inch,
        topMargin=0.75 * inch,
        bottomMargin=0.75 * inch,
    )

    styles = getSampleStyleSheet()
    title_style = styles["Title"]
    heading_style = styles["Heading2"]
    body_style = styles["BodyText"]

    story = [
        Paragraph("Compliance Risk Report", title_style),
        Spacer(1, 0.2 * inch),
    ]

    for report_data in risk_reports:
        status, level, score, message = _risk_export_fields(report_data)
        story.append(Paragraph(f"Assessment Status: {status}", body_style))
        story.append(
            Paragraph(f"Query: {report_data.get('query', '')}", body_style)
        )
        story.append(
            Paragraph(
                f"Risk Level: {level or 'Not assessed'}",
                body_style,
            )
        )
        story.append(
            Paragraph(
                f"Risk Score: {score if score is not None else 'Not assessed'}",
                body_style,
            )
        )

        signals = report_data.get("signals_found", [])

        if signals:
            story.append(Spacer(1, 0.2 * inch))
            story.append(Paragraph("Signals Found", heading_style))
            for signal in signals:
                story.append(Paragraph(f"- {signal}", body_style))

        evidence = report_data.get("evidence", [])

        if evidence:
            story.append(Spacer(1, 0.2 * inch))
            story.append(Paragraph("Evidence", heading_style))
            for item in evidence:
                story.append(
                    Paragraph(
                        f"- {item.get('evidence', '')} "
                        f"({item.get('source_path', '')})",
                        body_style,
                    )
                )

        recommendations = report_data.get("recommendations", [])

        if recommendations:
            story.append(Spacer(1, 0.2 * inch))
            story.append(Paragraph("Recommendations", heading_style))
            for recommendation in recommendations:
                story.append(Paragraph(f"- {recommendation}", body_style))

        if message:
            story.append(Spacer(1, 0.2 * inch))
            story.append(Paragraph("Summary", heading_style))
            story.append(Paragraph(escape(message), body_style))

        story.append(Spacer(1, 0.3 * inch))

    document.build(story)

    return buffer.getvalue(), "application/pdf"

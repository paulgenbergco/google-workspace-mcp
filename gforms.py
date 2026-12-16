"""Google Forms wrapper.

Every Forms API method used here (create, get, batchUpdate, setPublishSettings,
responses.list) accepts the full ``drive`` scope already in auth.SCOPES, so
adding Forms needed no new scope and no re-auth. The Forms API itself must be
enabled in the Cloud project that owns credentials/client_secret.json.

Questions are described with a small flat spec (see ``_build_item``) instead of
raw API JSON, so a caller can write
``{"type": "multiple_choice", "title": "Size?", "options": ["S", "M", "L"]}``.
"""

from typing import Any, Dict, List, Optional

from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

from gapi import RETRIES

FORM_MIME = "application/vnd.google-apps.form"

_CHOICE_TYPES = {
    "multiple_choice": "RADIO",
    "radio": "RADIO",
    "checkboxes": "CHECKBOX",
    "checkbox": "CHECKBOX",
    "dropdown": "DROP_DOWN",
}
_GRID_TYPES = {"grid": "RADIO", "checkbox_grid": "CHECKBOX"}
_RATING_ICONS = {"star": "STAR", "heart": "HEART", "thumb_up": "THUMB_UP"}

QUESTION_TYPES = sorted(
    ["short_text", "paragraph", "scale", "rating", "date", "time", "text", "page_break"]
    + list(_CHOICE_TYPES) + list(_GRID_TYPES)
)


def _options(values: List[Any]) -> List[Dict[str, Any]]:
    if not values:
        raise ValueError("choice questions need a non-empty 'options' list")
    return [{"value": str(v)} for v in values]


def _build_item(spec: Dict[str, Any]) -> Dict[str, Any]:
    """Turn a flat question spec into a Forms API Item."""
    kind = str(spec.get("type", "")).lower()
    title = spec.get("title", "")
    item: Dict[str, Any] = {"title": title}
    if spec.get("description"):
        item["description"] = spec["description"]

    if kind == "text":
        item["textItem"] = {}
        return item
    if kind in ("page_break", "section"):
        item["pageBreakItem"] = {}
        return item

    if kind in _GRID_TYPES:
        rows = spec.get("rows") or []
        if not rows:
            raise ValueError(f"'{kind}' questions need a non-empty 'rows' list")
        item["questionGroupItem"] = {
            "questions": [
                {"required": bool(spec.get("required", False)), "rowQuestion": {"title": str(r)}}
                for r in rows
            ],
            "grid": {
                "columns": {"type": _GRID_TYPES[kind], "options": _options(spec.get("columns") or [])},
                "shuffleQuestions": bool(spec.get("shuffle", False)),
            },
        }
        return item

    question: Dict[str, Any] = {"required": bool(spec.get("required", False))}

    if kind in ("short_text", "short_answer"):
        question["textQuestion"] = {"paragraph": False}
    elif kind == "paragraph":
        question["textQuestion"] = {"paragraph": True}
    elif kind in _CHOICE_TYPES:
        choice_type = _CHOICE_TYPES[kind]
        options = _options(spec.get("options") or [])
        if spec.get("other_option"):
            if choice_type == "DROP_DOWN":
                raise ValueError("'other_option' is not supported on dropdown questions")
            options.append({"isOther": True})
        question["choiceQuestion"] = {
            "type": choice_type,
            "options": options,
            "shuffle": bool(spec.get("shuffle", False)),
        }
    elif kind in ("scale", "linear_scale"):
        scale: Dict[str, Any] = {
            "low": int(spec.get("low", 1)),
            "high": int(spec.get("high", 5)),
        }
        if spec.get("low_label"):
            scale["lowLabel"] = spec["low_label"]
        if spec.get("high_label"):
            scale["highLabel"] = spec["high_label"]
        question["scaleQuestion"] = scale
    elif kind == "rating":
        icon = str(spec.get("icon", "star")).lower()
        if icon not in _RATING_ICONS:
            raise ValueError(f"rating 'icon' must be one of {sorted(_RATING_ICONS)}")
        question["ratingQuestion"] = {
            "ratingScaleLevel": int(spec.get("levels", 5)),
            "iconType": _RATING_ICONS[icon],
        }
    elif kind == "date":
        question["dateQuestion"] = {
            "includeTime": bool(spec.get("include_time", False)),
            "includeYear": bool(spec.get("include_year", True)),
        }
    elif kind == "time":
        question["timeQuestion"] = {"duration": bool(spec.get("duration", False))}
    else:
        raise ValueError(
            f"Unknown question type '{spec.get('type')}'. Use one of: {', '.join(QUESTION_TYPES)}"
        )

    if spec.get("points") is not None or spec.get("correct_answers"):
        grading: Dict[str, Any] = {"pointValue": int(spec.get("points") or 0)}
        if spec.get("correct_answers"):
            grading["correctAnswers"] = {
                "answers": [{"value": str(a)} for a in spec["correct_answers"]]
            }
        question["grading"] = grading

    item["questionItem"] = {"question": question}
    return item


def _summarize_item(item: Dict[str, Any], index: int) -> Dict[str, Any]:
    """Compact view of an Item: what it is and the IDs needed to edit it."""
    out: Dict[str, Any] = {
        "index": index,
        "itemId": item.get("itemId"),
        "title": item.get("title", ""),
    }
    if item.get("description"):
        out["description"] = item["description"]

    if "questionItem" in item:
        q = item["questionItem"].get("question", {})
        out["questionId"] = q.get("questionId")
        out["required"] = q.get("required", False)
        if "textQuestion" in q:
            out["type"] = "paragraph" if q["textQuestion"].get("paragraph") else "short_text"
        elif "choiceQuestion" in q:
            cq = q["choiceQuestion"]
            out["type"] = {"RADIO": "multiple_choice", "CHECKBOX": "checkboxes",
                           "DROP_DOWN": "dropdown"}.get(cq.get("type"), cq.get("type"))
            out["options"] = [o.get("value", "Other") if not o.get("isOther") else "Other"
                              for o in cq.get("options", [])]
        elif "scaleQuestion" in q:
            out["type"] = "scale"
            out["scale"] = q["scaleQuestion"]
        elif "ratingQuestion" in q:
            out["type"] = "rating"
            out["rating"] = q["ratingQuestion"]
        elif "dateQuestion" in q:
            out["type"] = "date"
        elif "timeQuestion" in q:
            out["type"] = "time"
        elif "fileUploadQuestion" in q:
            out["type"] = "file_upload"
        if "grading" in q:
            out["grading"] = q["grading"]
    elif "questionGroupItem" in item:
        group = item["questionGroupItem"]
        grid = group.get("grid", {})
        cols = grid.get("columns", {})
        out["type"] = "checkbox_grid" if cols.get("type") == "CHECKBOX" else "grid"
        out["columns"] = [o.get("value") for o in cols.get("options", [])]
        out["rows"] = [
            {"questionId": q.get("questionId"), "title": q.get("rowQuestion", {}).get("title")}
            for q in group.get("questions", [])
        ]
    elif "pageBreakItem" in item:
        out["type"] = "page_break"
    elif "textItem" in item:
        out["type"] = "text"
    elif "imageItem" in item:
        out["type"] = "image"
    elif "videoItem" in item:
        out["type"] = "video"
    return out


class FormsService:
    def __init__(self, credentials: Credentials, account_name: str = ""):
        self.service = build("forms", "v1", credentials=credentials)
        self._credentials = credentials
        self.account_name = account_name

    # ------------------------------------------------------------------ helpers

    def _urls(self, form: Dict[str, Any]) -> Dict[str, Any]:
        form_id = form.get("formId", "")
        return {
            "formId": form_id,
            "title": form.get("info", {}).get("title", ""),
            "responderUri": form.get("responderUri"),
            "editUrl": f"https://docs.google.com/forms/d/{form_id}/edit",
            "linkedSheetId": form.get("linkedSheetId"),
            "publishState": form.get("publishSettings", {}).get("publishState"),
        }

    def _batch(self, form_id: str, requests: List[Dict[str, Any]]) -> Dict[str, Any]:
        return self.service.forms().batchUpdate(
            formId=form_id,
            body={"requests": requests, "includeFormInResponse": False},
        ).execute(num_retries=RETRIES)

    def _item_count(self, form_id: str) -> int:
        form = self.service.forms().get(formId=form_id).execute(num_retries=RETRIES)
        return len(form.get("items", []))

    # ------------------------------------------------------------------ read

    def get(self, form_id: str, raw: bool = False) -> Dict[str, Any]:
        """Form metadata plus a compact list of items with their IDs."""
        form = self.service.forms().get(formId=form_id).execute(num_retries=RETRIES)
        if raw:
            return form
        result = self._urls(form)
        result["description"] = form.get("info", {}).get("description", "")
        result["isQuiz"] = form.get("settings", {}).get("quizSettings", {}).get("isQuiz", False)
        result["items"] = [_summarize_item(it, i) for i, it in enumerate(form.get("items", []))]
        return result

    def list_responses(
        self,
        form_id: str,
        max_results: int = 100,
        page_token: Optional[str] = None,
        since: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Responses with answers keyed by question title instead of opaque IDs."""
        form = self.service.forms().get(formId=form_id).execute(num_retries=RETRIES)
        titles: Dict[str, str] = {}
        for item in form.get("items", []):
            if "questionItem" in item:
                qid = item["questionItem"]["question"].get("questionId")
                titles[qid] = item.get("title", qid)
            elif "questionGroupItem" in item:
                for q in item["questionGroupItem"].get("questions", []):
                    row = q.get("rowQuestion", {}).get("title", "")
                    titles[q.get("questionId")] = f"{item.get('title', '')} [{row}]"

        kwargs: Dict[str, Any] = {"formId": form_id, "pageSize": min(max(max_results, 1), 5000)}
        if page_token:
            kwargs["pageToken"] = page_token
        if since:
            kwargs["filter"] = f"timestamp >= {since}"
        resp = self.service.forms().responses().list(**kwargs).execute(num_retries=RETRIES)

        responses = []
        for r in resp.get("responses", []):
            answers: Dict[str, Any] = {}
            for qid, ans in r.get("answers", {}).items():
                key = titles.get(qid, qid)
                if "textAnswers" in ans:
                    values = [a.get("value", "") for a in ans["textAnswers"].get("answers", [])]
                    answers[key] = values[0] if len(values) == 1 else values
                elif "fileUploadAnswers" in ans:
                    answers[key] = [
                        {"fileId": f.get("fileId"), "fileName": f.get("fileName")}
                        for f in ans["fileUploadAnswers"].get("answers", [])
                    ]
                else:
                    answers[key] = ans
            entry: Dict[str, Any] = {
                "responseId": r.get("responseId"),
                "submitted": r.get("lastSubmittedTime") or r.get("createTime"),
                "answers": answers,
            }
            if r.get("respondentEmail"):
                entry["respondentEmail"] = r["respondentEmail"]
            if r.get("totalScore") is not None:
                entry["totalScore"] = r["totalScore"]
            responses.append(entry)

        return {
            "formId": form_id,
            "title": form.get("info", {}).get("title", ""),
            "count": len(responses),
            "responses": responses,
            "nextPageToken": resp.get("nextPageToken"),
        }

    # ------------------------------------------------------------------ write

    def create(
        self,
        title: str,
        description: Optional[str] = None,
        document_title: Optional[str] = None,
        questions: Optional[List[Dict[str, Any]]] = None,
        is_quiz: bool = False,
        publish: bool = True,
        folder_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Create a form, then add description, quiz mode and questions in one batch.

        The API's create call only accepts a title; everything else has to go
        through batchUpdate afterwards.
        """
        # Without documentTitle the Drive file is named "Untitled form" even
        # though responders see the title, so default it to the title.
        info: Dict[str, Any] = {"title": title, "documentTitle": document_title or title}
        form = self.service.forms().create(body={"info": info}).execute(num_retries=RETRIES)
        form_id = form["formId"]

        requests: List[Dict[str, Any]] = []
        if description:
            requests.append({
                "updateFormInfo": {"info": {"description": description}, "updateMask": "description"}
            })
        if is_quiz:
            requests.append({
                "updateSettings": {
                    "settings": {"quizSettings": {"isQuiz": True}},
                    "updateMask": "quizSettings.isQuiz",
                }
            })
        for i, spec in enumerate(questions or []):
            requests.append({"createItem": {"item": _build_item(spec), "location": {"index": i}}})
        if requests:
            self._batch(form_id, requests)

        warnings: List[str] = []
        try:
            self.set_publish_settings(form_id, publish, publish)
        except Exception as exc:  # legacy forms and old client libraries lack this
            warnings.append(f"Could not set publish state: {exc}")

        if folder_id:
            drive = build("drive", "v3", credentials=self._credentials)
            meta = drive.files().get(
                fileId=form_id, fields="parents", supportsAllDrives=True
            ).execute(num_retries=RETRIES)
            drive.files().update(
                fileId=form_id,
                addParents=folder_id,
                removeParents=",".join(meta.get("parents", [])),
                fields="id, parents",
                supportsAllDrives=True,
            ).execute(num_retries=RETRIES)

        result = self.get(form_id)
        if warnings:
            result["warnings"] = warnings
        return result

    def add_questions(
        self, form_id: str, questions: List[Dict[str, Any]], index: Optional[int] = None
    ) -> Dict[str, Any]:
        """Insert questions at `index` (default: end of form), in the order given."""
        if not questions:
            raise ValueError("'questions' must be a non-empty list")
        start = index if index is not None else self._item_count(form_id)
        requests = [
            {"createItem": {"item": _build_item(spec), "location": {"index": start + i}}}
            for i, spec in enumerate(questions)
        ]
        self._batch(form_id, requests)
        return self.get(form_id)

    def update_info(
        self,
        form_id: str,
        title: Optional[str] = None,
        description: Optional[str] = None,
        is_quiz: Optional[bool] = None,
    ) -> Dict[str, Any]:
        requests: List[Dict[str, Any]] = []
        info: Dict[str, Any] = {}
        mask: List[str] = []
        if title is not None:
            info["title"] = title
            mask.append("title")
        if description is not None:
            info["description"] = description
            mask.append("description")
        if mask:
            requests.append({"updateFormInfo": {"info": info, "updateMask": ",".join(mask)}})
        if is_quiz is not None:
            requests.append({
                "updateSettings": {
                    "settings": {"quizSettings": {"isQuiz": bool(is_quiz)}},
                    "updateMask": "quizSettings.isQuiz",
                }
            })
        if not requests:
            raise ValueError("Nothing to update: pass title, description or is_quiz")
        self._batch(form_id, requests)
        return self.get(form_id)

    def delete_item(self, form_id: str, index: int) -> Dict[str, Any]:
        self._batch(form_id, [{"deleteItem": {"location": {"index": int(index)}}}])
        return self.get(form_id)

    def move_item(self, form_id: str, from_index: int, to_index: int) -> Dict[str, Any]:
        self._batch(form_id, [{
            "moveItem": {
                "originalLocation": {"index": int(from_index)},
                "newLocation": {"index": int(to_index)},
            }
        }])
        return self.get(form_id)

    def set_publish_settings(
        self, form_id: str, published: bool, accepting_responses: Optional[bool] = None
    ) -> Dict[str, Any]:
        """Publish/unpublish a form and open/close it for responses.

        Accepting responses while unpublished is not allowed by the API, so it
        is forced to False when `published` is False.
        """
        forms = self.service.forms()
        if not hasattr(forms, "setPublishSettings"):
            raise RuntimeError(
                "google-api-python-client is too old for forms.setPublishSettings; "
                "run: .venv/bin/python -m pip install -U google-api-python-client"
            )
        accepting = bool(published if accepting_responses is None else accepting_responses)
        if not published:
            accepting = False
        return forms.setPublishSettings(
            formId=form_id,
            body={
                "publishSettings": {
                    "publishState": {"isPublished": bool(published), "isAcceptingResponses": accepting}
                },
                "updateMask": "publishState",
            },
        ).execute(num_retries=RETRIES)

    def batch_update(self, form_id: str, requests: List[Dict[str, Any]]) -> Dict[str, Any]:
        return self.service.forms().batchUpdate(
            formId=form_id, body={"requests": requests}
        ).execute(num_retries=RETRIES)

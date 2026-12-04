"""Reconcile legacy pack usage using the recorded weight and job recipe."""

from math import isclose, isfinite
import re


def _number(value):
    try:
        number = float(str(value).replace(",", ""))
    except (ValueError, TypeError):
        return 0.0
    return number if isfinite(number) else 0.0


def _job_code(value):
    text = str(value or "").strip().casefold()
    return str(int(text)) if text.isdecimal() else text


def _identity(part):
    product_id = str(part.get("part_product_id") or part.get("product_id") or "").strip()
    sku = str(part.get("sku") or part.get("part_sku") or part.get("product_sku") or "").strip().casefold()
    return product_id, sku


def _weight_recipe(payload):
    if not isinstance(payload, dict):
        return []
    data = payload["data"] if isinstance(payload.get("data"), dict) else {}
    job = next((row for row in (data.get("job"), payload.get("job")) if isinstance(row, dict)), {})
    details = next((row for row in (job.get("job_details"), payload.get("job_details"), data.get("job_details"))
                    if isinstance(row, dict)), {})
    parts = next((
        rows for rows in (data.get("parts"), details.get("parts"), details.get("part_ids"),
                          data.get("part_ids"), payload.get("part_ids"))
        if isinstance(rows, (list, dict))
    ), [])
    if isinstance(parts, dict):
        parts = [parts]
    recipe = []
    for part in parts:
        if not isinstance(part, dict) or not any(_identity(part)):
            continue
        approved = next((part[k] for k in ("approve_part_qty", "approved_part_qty", "approved_qty")
                         if part.get(k) not in (None, "")), None)
        if approved is not None and _number(approved) <= 0:
            continue
        unit = " ".join(str(part.get(key) or "") for key in (
            "unit", "uom", "part_unit", "qty_unit", "quantity_unit", "request_part_unit", "request_unit",
        )).lower()
        name = str(part.get("name") or part.get("part_name") or part.get("material_name") or "").upper()
        weighed = re.search(r"\b(kgs?|kilograms?)\b", unit) or (
            not re.search(r"\b(pcs?|pieces?|ea|each|units?)\b", unit)
            and (_identity(part)[1].startswith("z-rm") or " KG" in f" {name} " or "KGS" in name)
        )
        if not weighed:
            continue
        rate = next((qty for k in ("part_qty_per_unit", "qty_per_unit", "quantity_per_unit",
                                    "part_quantity_per_unit", "component_qty_per_unit")
                     if (qty := _number(part.get(k))) > 0), 0.0)
        if rate <= 0:
            approved_output = _number(job.get("approve_qty") or job.get("approved_qty"))
            if _number(approved) > 0 and approved_output > 0:
                rate = _number(approved) / approved_output
            else:
                requested_output = _number(job.get("request_qty") or job.get("requested_qty") or job.get("qty") or job.get("quantity"))
                requested = _number(part.get("request_part_qty") or part.get("required_qty") or part.get("qty") or part.get("quantity"))
                if requested_output > 0:
                    rate = requested / requested_output
        recipe.append((_identity(part), rate))
    return recipe


def _recipe_shares(entries, recipe):
    if len(entries) != len(recipe) or any(rate <= 0 for _, rate in recipe):
        return []
    rates = []
    matched = set()
    for _, entry in entries:
        product_id, sku = _identity(entry)
        matches = [index for index, ((recipe_id, recipe_sku), _) in enumerate(recipe)
                   if (product_id == recipe_id if product_id and recipe_id else sku and sku == recipe_sku)]
        if len(matches) != 1 or matches[0] in matched:
            return []
        matched.add(matches[0])
        rates.append(recipe[matches[0]][1])
    total = sum(rates)
    return [rate / total for rate in rates] if isfinite(total) else []


def reconciled_pack_history(snapshot):
    """Return packs with only provably duplicated app weights recalculated."""
    packs = snapshot.get("product_pack_history_logs") or []
    main_code = _job_code(snapshot.get("job_code"))
    payloads = {main_code: snapshot.get("job_payload")}
    for linked in snapshot.get("linkage_jobs") or []:
        if isinstance(linked, dict) and (code := _job_code(linked.get("job_code"))) and code != main_code:
            payloads[code] = linked.get("job_payload")
    linked_code = _job_code(snapshot.get("linkage_job_code"))
    if linked_code and linked_code not in payloads:
        payloads[linked_code] = snapshot.get("linkage_job_payload")
    recipes = {}
    result = list(packs)
    for pack_index, pack in enumerate(packs):
        if not isinstance(pack, dict) or pack.get("voided"):
            continue
        entries = pack.get("raw_part_consumption")
        if not isinstance(entries, list):
            continue
        by_job = {}
        for index, entry in enumerate(entries):
            if isinstance(entry, dict) and str(entry.get("unit") or "").lower() == "kg":
                owner = _job_code(entry.get("required_from_job_code")) or main_code
                by_job.setdefault(owner, []).append((index, entry))
        updated = list(entries)
        changed = False
        for owner, material_entries in by_job.items():
            if len(material_entries) < 2:
                continue
            first = material_entries[0][1]
            weight = _number(first.get("part_qty_per_unit_kg"))
            units = _number(first.get("produced_units"))
            if weight <= 0 or units <= 0 or any(
                entry.get("recipe_weight_share") is not None
                or entry.get("part_qty_per_unit_source") != "app"
                or not isclose(_number(entry.get("part_qty_per_unit_kg")), weight)
                or not isclose(_number(entry.get("part_qty_per_unit_grams")), weight * 1000)
                or _number(entry.get("produced_units")) != units
                or not isclose(_number(entry.get("used_qty_kg")), weight * units)
                for _, entry in material_entries
            ):
                continue
            if owner not in recipes:
                recipes[owner] = _weight_recipe(payloads.get(owner))
            shares = _recipe_shares(material_entries, recipes[owner])
            for (index, entry), share in zip(material_entries, shares):
                rate = weight * share
                updated[index] = dict(
                    entry,
                    legacy_duplicate_app_weight_kg=weight,
                    legacy_used_qty_kg=entry["used_qty_kg"],
                    recipe_weight_share=share,
                    part_qty_per_unit=rate,
                    part_qty_per_unit_kg=rate,
                    part_qty_per_unit_grams=rate * 1000,
                    used_qty=rate * units,
                    used_qty_kg=rate * units,
                )
                changed = True
        if changed:
            first_weight = next(entry for entry in updated if isinstance(entry, dict)
                                and str(entry.get("unit") or "").lower() == "kg")
            result[pack_index] = dict(
                pack, raw_part_consumption=updated,
                raw_part_qty_per_unit_kg=first_weight.get("part_qty_per_unit_kg"),
                raw_part_qty_per_unit_grams=first_weight.get("part_qty_per_unit_grams"),
            )
    return result

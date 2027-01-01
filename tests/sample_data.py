"""Small made-up cities, so that the tests need no download."""
import json
import time

import company_finder as cf
import places


COLUMNS = {"id": "VARCHAR", "name": "VARCHAR", "websites": "VARCHAR[]", "emails": "VARCHAR[]", "socials": "VARCHAR[]",
           "phones": "VARCHAR[]", "street": "VARCHAR", "locality": "VARCHAR", "region": "VARCHAR", "postcode": "VARCHAR", "category": "VARCHAR",
           "hierarchy": "VARCHAR[]", "basic_category": "VARCHAR", "confidence": "DOUBLE", "lon": "DOUBLE", "lat": "DOUBLE"}


def place(i, name, site, category="software_development", locality="Noida", conf=0.9, phone="+911", lon=77.35, lat=28.55,
          postcode="201301", social=None, region="IN-UP", email=None):
    top = "education" if category == "specialty_school" else "services_and_business"
    return {"id": str(i), "name": name, "websites": [site] if site else None, "socials": [social] if social else None,
            "emails": [email] if email else None, "phones": [phone] if phone else None, "street": "1 Road",
            "locality": locality, "region": region, "postcode": postcode, "category": category,
            "hierarchy": [top, category] if category else None, "basic_category": category,
            "confidence": conf, "lon": lon, "lat": lat}


def save_city(data_dir, city_id, rows):
    """Store the places as if the city had just been downloaded."""
    parquet, meta = cf.cache_paths(data_dir, city_id)
    source = data_dir / "rows.json"
    source.write_text(json.dumps(rows), encoding="utf-8")
    con = cf.connect(data_dir)
    con.execute(f"COPY (SELECT * FROM read_json('{source.as_posix()}', columns = {COLUMNS})) TO '{parquet.as_posix()}' (FORMAT parquet)")
    con.close()
    cf.write_json(meta, {"format": cf.CACHE_FORMAT, "release": "2026-01-01.0", "saved": time.time(), "rows": len(rows),
                         "bbox": list(places.cities()[city_id].bbox)})

import fitz  # PyMuPDF
from flask import Flask, request, render_template_string
import os
import re
import json

app = Flask(__name__)

# ---------------------- HTML ----------------------
HTML = """
<!DOCTYPE html>
<html>
<head>
    <title>Resume Parser</title>
</head>
<body>
    <h1>Upload Resume</h1>
    <form method="POST" enctype="multipart/form-data">
        <input type="file" name="resume" required>
        <button type="submit">Extract</button>
    </form>
    {% if extracted %}
        <h2>Results</h2>
        <h3>Education</h3>
        <pre>{{ education }}</pre>
        <h3>Experience</h3>
        <pre>{{ experience }}</pre>
        <h3>Skills</h3>
        <pre>{{ skills }}</pre>
    {% endif %}
</body>
</html>
"""

# ---------------------- Unicode Cleaner ----------------------
def clean_text(s):
    if not isinstance(s, str):
        return s
    s = re.sub(r"[\u200b\u200e\u200f\xa0]", "", s)  # remove invisible spaces
    s = re.sub(r"\s+", " ", s)  # collapse multiple spaces
    return s.strip()

def clean_data_structure(data):
    if isinstance(data, dict):
        return {k: clean_data_structure(v) for k, v in data.items()}
    elif isinstance(data, list):
        return [clean_data_structure(v) for v in data]
    elif isinstance(data, str):
        return clean_text(data)
    return data

# ---------------------- PDF Extraction ----------------------
def is_bold(span):
    return "Bold" in span['font']

def extract_text_items(pdf_path):
    doc = fitz.open(pdf_path)
    items = []
    for page in doc:
        data = page.get_text("dict")
        for block in data["blocks"]:
            if "lines" not in block:
                continue
            for line in block["lines"]:
                for span in line["spans"]:
                    items.append({
                        "text": span["text"].strip(),
                        "x": span["bbox"][0],
                        "y": span["bbox"][1],
                        "size": span["size"],
                        "font": span["font"],
                        "bold": is_bold(span)
                    })
    return items

def group_into_lines(items, y_tolerance=2):
    lines = []
    items = sorted(items, key=lambda i: (round(i["y"]), i["x"]))
    current_line = []
    current_y = None

    for item in items:
        if not item["text"]:
            continue
        if current_y is None:
            current_y = round(item["y"])
            current_line.append(item)
        else:
            if abs(round(item["y"]) - current_y) <= y_tolerance:
                current_line.append(item)
            else:
                lines.append(current_line)
                current_line = [item]
                current_y = round(item["y"])
    if current_line:
        lines.append(current_line)
    return [" ".join(i["text"] for i in line) for line in lines]

# ---------------------- Section Detection ----------------------
SECTION_KEYWORDS = ["EDUCATION", "EXPERIENCE", "SKILLS"]

def detect_sections(lines):
    sections = {}
    current_section = None
    for line in lines:
        clean_line = line.strip()
        if clean_line.upper() in SECTION_KEYWORDS or re.match(r"^[A-Z\s]+$", clean_line) and len(clean_line) < 40:
            current_section = clean_line.upper()
            sections[current_section] = []
        elif current_section:
            sections[current_section].append(clean_line)
    return sections

# ---------------------- Parsing Functions ----------------------
DEGREE_KEYWORDS = [
    "BS", "BSc", "Bachelor", "MS", "MSc", "Master", "PhD", "Associate", "Diploma"
]

def parse_education(lines):
    education = []
    current_entry = {"degree": "", "school": "", "date": ""}

    for i, line in enumerate(lines):
        line = line.strip()
        if any(deg.lower() in line.lower() for deg in DEGREE_KEYWORDS):
            current_entry["degree"] = line
            if i + 1 < len(lines):
                school_line = lines[i + 1].strip()
                date_match = re.search(r"(?:19|20)\d{2}(?:\s*[-–]\s*(?:19|20)\d{2})?", school_line)
                if date_match:
                    current_entry["date"] = date_match.group()
                    current_entry["school"] = school_line.replace(current_entry["date"], "").strip()
                else:
                    current_entry["school"] = school_line
        elif "university" in line.lower() or "school" in line.lower() or "college" in line.lower():
            current_entry["school"] = line
            date_match = re.search(r"(?:19|20)\d{2}(?:\s*[-–]\s*(?:19|20)\d{2})?", line)
            if date_match:
                current_entry["date"] = date_match.group()
        if current_entry["degree"] and current_entry["school"]:
            education.append(current_entry.copy())
            current_entry = {"degree": "", "school": "", "date": ""}
    return education

def parse_experience(lines):
    experience = []
    current_entry = {"company": "", "job_title": "", "date": "", "descriptions": []}
    date_pattern = re.compile(r"(?:19|20)\d{2}.*?(?:19|20)\d{2}|Present", re.IGNORECASE)

    for line in lines:
        line = line.strip()
        if not line:
            continue
        if date_pattern.search(line) and (any(w in line for w in [" - ", "–"]) or "Present" in line):
            if current_entry["company"]:
                experience.append(current_entry.copy())
                current_entry = {"company": "", "job_title": "", "date": "", "descriptions": []}
            current_entry["date"] = line
        elif any(keyword in line.lower() for keyword in ["engineer", "developer", "intern", "manager", "scientist"]):
            current_entry["job_title"] = line
        elif line.startswith("●") or line.startswith("-") or line.startswith("•"):
            current_entry["descriptions"].append(line.lstrip("●•- ").strip())
        elif "tech stack" not in line.lower():
            if not current_entry["company"]:
                current_entry["company"] = line
    if current_entry["company"]:
        experience.append(current_entry.copy())
    return experience

def parse_skills(lines):
    skills = []
    for line in lines:
        line = re.sub(r"^(Programming & Tools:|Domains:|Certifications:)\s*", "", line, flags=re.IGNORECASE)
        parts = [s.strip() for s in re.split(r",|\s{2,}", line) if s.strip()]
        skills.extend(parts)
    seen = set()
    clean_skills = []
    for skill in skills:
        if skill.lower() not in seen:
            clean_skills.append(skill)
            seen.add(skill.lower())
    return clean_skills

# ---------------------- Flask Route ----------------------
@app.route("/", methods=["GET", "POST"])
def index():
    extracted_data = None
    if request.method == "POST":
        file = request.files["resume"]
        if file:
            filepath = os.path.join("uploads", file.filename)
            os.makedirs("uploads", exist_ok=True)
            file.save(filepath)

            if not filepath.lower().endswith(".pdf"):
                return "Only PDF resumes supported in this version", 400

            items = extract_text_items(filepath)
            lines = group_into_lines(items)
            sections = detect_sections(lines)

            extracted_data = {
                "Education": parse_education(sections.get("EDUCATION", [])),
                "Experience": parse_experience(sections.get("EXPERIENCE", [])),
                "Skills": parse_skills(sections.get("SKILLS", []))
            }

            extracted_data = clean_data_structure(extracted_data)

            return render_template_string(
                HTML,
                extracted=True,
                education=json.dumps(extracted_data["Education"], indent=2, ensure_ascii=False),
                experience=json.dumps(extracted_data["Experience"], indent=2, ensure_ascii=False),
                skills=json.dumps(extracted_data["Skills"], indent=2, ensure_ascii=False)
            )

    return render_template_string(HTML, extracted=False)

if __name__ == "__main__":
    app.run(port=5000, debug=True)

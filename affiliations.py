"""Canonical display names shared by registration, account creation and profile editing."""
PROGRAMS = (
    "Bachelor of Industrial Technology (BIT)",
    "Bachelor of Library and Information Science (BLIS)",
    "Bachelor of Science in Computer Engineering (BSCpE)",
    "Bachelor of Science in Electronics Engineering (BSECE)",
    "Bachelor of Science in Entrepreneurship (BS Entrep)",
    "Bachelor of Technical-Vocational Teacher Education (BTVTEd)",
    "Certificate of Technology (COT)",
)
FACULTIES = (
    "Faculty of Business and Entrepreneurship", "Faculty of Engineering",
    "Faculty of Graduate Studies", "Faculty of Industrial Technology",
    "Faculty of Library and Information Science", "Faculty of Teacher Education",
)
OFFICES = (
    "Accounting Office", "Admission and Scholarship Office",
    "Cashier's Office / Treasury Office", "College Library",
    "Guidance and Counseling Office", "Human Resource Development Office (HRDO)",
    "Information and Communication Technology Office (ICTO)", "Registrar's Office",
)
OTHER_OFFICES = (
    "Budget Office", "Building and Estate Office", "Environmental and Occupational Safety and Health Office",
    "Gender and Development (GAD) Office", "General Services Office (GSO)", "Income Generation Project (IGP) Office",
    "Medical and Dental Clinic", "Office of Student Affairs and Services (OSAS)", "Procurement Office",
    "Publications Office", "Records Management and Data Privacy Office", "Shoe and Leather Craft Development Center",
    "Supply and Property Management Office",
)
def affiliation_options(kind):
    return PROGRAMS if kind == "STUDENT" else FACULTIES if kind == "FACULTY" else OFFICES

def selected_affiliation(form, kind, key, errors, *, existing="", required=True):
    choice = form.get(key, "")
    if choice in affiliation_options(kind):
        return choice
    if not choice and not required:
        return ""
    value = form.get(key + "_other", "").strip() if choice == "__other__" else ""
    if value and value == existing:
        return value
    if kind != "FACULTY" and 2 <= len(value) <= 80 and value[0].isupper() and all(c.isalpha() or c in " ()-/'" for c in value):
        if kind != "STUDENT":
            return next((name for name in OTHER_OFFICES if name.casefold() == value.casefold()), value)
        return value
    errors["program" if key == "program" else "department"] = "Choose a listed option or enter a valid affiliation where Other is available."
    return value

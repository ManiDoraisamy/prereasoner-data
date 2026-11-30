"""The source list of the judge half of the third round (2026-11-30): one entry per workbook, in the format of
regress/sets/fresh_dev/scripts/sources.py. The third round's sources were found, downloaded, rendered and questioned as
one list in fresh_dev (its scripts are copied here unchanged), then split by workbook: the sources sorted by the sha256
of their id, the odd positions here (work/split.json). Imported by download.py, gen.py, exec_step.py and
build_outputs.py."""

FED = ("Public domain: U.S. Government work (17 U.S.C. 105)", "https://www.usa.gov/government-works")
SOC_FED = ("Public Domain U.S. Government (portal metadata)", "https://www.usa.gov/government-works")
CHHS = ("CHHS Open Data Portal Terms of Use (no open license named)", "https://data.chhs.ca.gov/pages/terms")
CENSUS = "https://www2.census.gov/programs-surveys/"
ERS = "https://www.ers.usda.gov/"
FISCAL = "https://api.fiscaldata.treasury.gov/services/api/fiscal_service/"


def soc(domain, view_id):
    return f"https://{domain}/api/views/{view_id}/rows.csv?accessType=DOWNLOAD"


def page(domain, view_id):
    return f"https://{domain}/d/{view_id}"


# (id, domain, publisher, kind, url, zip member or None, landing page, license, license_url)
SOURCES = [
    ("census_state_local_government_finances_2022", "other", "U.S. Census Bureau (Annual Survey of State and Local Government Finances 2022)", "direct",
     CENSUS + "gov-finances/tables/2022/22slsstab1.xlsx", None,
     "https://www.census.gov/programs-surveys/gov-finances.html", *FED),
    ("census_p60_288_table_a1", "health", "U.S. Census Bureau (Current Population Reports P60-288, table A-1)", "direct",
     CENSUS + "demo/tables/p60/288/tableA1.xlsx", None,
     "https://www.census.gov/library/publications/2025/demo/p60-288.html", *FED),
    ("census_quarterly_state_tax_revenue_2025_q2", "other", "U.S. Census Bureau (Quarterly Summary of State and Local Tax Revenue, table 3)", "direct",
     CENSUS + "qtax/tables/2025/q2t3.xlsx", None,
     "https://www.census.gov/programs-surveys/qtax.html", *FED),
    ("census_annual_retail_trade_sales_2022", "other", "U.S. Census Bureau (Annual Retail Trade Survey 2022)", "direct",
     CENSUS + "arts/tables/2022/sales.xlsx", None,
     "https://www.census.gov/programs-surveys/arts.html", *FED),
    ("va_vetpop2023_state_table_6l", "other", "U.S. Department of Veterans Affairs (NCVAS, Veteran Population Projection Model 2023, table 6L)", "direct",
     "https://www.va.gov/vetdata/docs/Demographics/New_Vetpop_Model/6L_VetPop2023_State_NCVAS.xlsx", None,
     "https://www.va.gov/vetdata/veteran_population.asp", *FED),
    ("hud_picture_of_subsidized_households_state_2024", "other", "HUD (Picture of Subsidized Households 2024, state summary)", "direct",
     "https://www.huduser.gov/portal/datasets/pictures/files/STATE_2024_2020census.xlsx", None,
     "https://www.huduser.gov/portal/datasets/assthsg.html", *FED),
    ("fhwa_nbi_bridge_condition_by_functional_class_2024", "other", "FHWA (National Bridge Inventory, bridge condition by functional classification)", "direct",
     "https://www.fhwa.dot.gov/bridge/nbi/no10/condition24.xlsx", None,
     "https://www.fhwa.dot.gov/bridge/nbi/no10/condition24.cfm", *FED),
    ("faa_aerospace_forecast_carriers_2026", "other", "FAA (Aerospace Forecast, tables 5-23)", "direct",
     "https://www.faa.gov/data_research/aviation/aerospace_forecasts/2026_Forecast_US_Commercial_Foreign_Flag_Carriers_Tables_5-23-1.xlsx", None,
     "https://www.faa.gov/data_research/aviation/aerospace_forecasts", *FED),
    ("nsf_federal_funds_rd_table_a4", "other", "NSF NCSES (Survey of Federal Funds for Research and Development, FY 2023-2024)", "direct",
     "https://ncses.nsf.gov/pubs/nsf25328/assets/technical-tables/tables/nsf25328-taba-004.xlsx", None,
     "https://ncses.nsf.gov/surveys/federal-funds-research-development/2023-2024", *FED),
    ("treasury_average_interest_rates", "other", "U.S. Treasury Bureau of the Fiscal Service (Average Interest Rates on U.S. Treasury Securities)", "csv",
     FISCAL + "v2/accounting/od/avg_interest_rates?format=csv&page[size]=10000", None,
     "https://fiscaldata.treasury.gov/datasets/average-interest-rates-treasury-securities/", *FED),
    ("me_revenue_annual_taxable_sales_by_town", "other", "Maine Revenue Services (taxable sales reports, annual by town)", "direct",
     "https://www.maine.gov/revenue/sites/maine.gov.revenue/files/inline-files/TownAnnual2026_0.xlsx", None,
     "https://www.maine.gov/revenue/taxes/tax-policy-office/sales-tax-reports",
     "State of Maine government work (no license named)", "https://www.maine.gov/revenue/"),
    ("ca_dof_e1_population_estimates_2026", "other", "California Department of Finance (E-1 population estimates)", "direct",
     "https://dof.ca.gov/media/docs/forecasting/Demographics/estimates-e1/E-1_2026_InternetVersion.xlsx", None,
     "https://dof.ca.gov/forecasting/demographics/estimates/e-1/",
     "State of California government work (no license named)", "https://dof.ca.gov/"),
    ("in_doe_corporation_enrollment_by_grade", "other", "Indiana Department of Education (Data Center and Reports)", "direct",
     "https://www.in.gov/doe/files/corporation-enrollment-grade-2006-26.xlsx", None,
     "https://www.in.gov/doe/it/data-center-and-reports/",
     "State of Indiana government work (no license named)", "https://www.in.gov/doe/"),
    ("ne_nde_county_membership_by_grade_2025_26", "other", "Nebraska Department of Education (Data Reports, membership)", "csv",
     "https://www.education.ne.gov/wp-content/uploads/2025/12/CountyMembershipByGrade_20252026.csv", None,
     "https://www.education.ne.gov/dataservices/data-reports/",
     "State of Nebraska government work (no license named)", "https://www.education.ne.gov/"),
    ("ne_nde_student_absences_by_district_2025_26", "other", "Nebraska Department of Education (Data Reports, student absences)", "direct",
     "https://www.education.ne.gov/wp-content/uploads/2026/09/2025-2026-Student-Absences-Counts-by-District.xlsx", None,
     "https://www.education.ne.gov/dataservices/data-reports/",
     "State of Nebraska government work (no license named)", "https://www.education.ne.gov/"),
    ("ne_revenue_annual_sales_tax_summary", "other", "Nebraska Department of Revenue (sales tax data, annual report table 4)", "direct",
     "https://revenue.nebraska.gov/sites/default/files/doc/research/annual_report/Table%204%20Replacement.xlsx", None,
     "https://revenue.nebraska.gov/research/statistics/sales-tax-data",
     "State of Nebraska government work (no license named)", "https://revenue.nebraska.gov/"),
    ("sd_doe_fall_enrollment_public_districts_2025", "other", "South Dakota Department of Education (fall enrollment)", "direct",
     "https://doe.sd.gov/ofm/documents/Pubdisgr-2025.xlsx", None,
     "https://doe.sd.gov/ofm/enrollment.aspx",
     "State of South Dakota government work (no license named)", "https://doe.sd.gov/"),
    ("ak_dol_population_components_of_change", "other", "Alaska Department of Labor and Workforce Development (population estimates)", "direct",
     "https://live.laborstats.alaska.gov/pop/estimates/data/ComponentsOfChangeAK.xlsx", None,
     "https://live.laborstats.alaska.gov/data-pages/alaska-population-estimates",
     "State of Alaska government work (no license named)", "https://live.laborstats.alaska.gov/"),
    ("ak_dol_population_by_borough_census_area", "other", "Alaska Department of Labor and Workforce Development (population estimates)", "direct",
     "https://live.laborstats.alaska.gov/pop/estimates/data/TotalPopulationBCA.xlsx", None,
     "https://live.laborstats.alaska.gov/data-pages/alaska-population-estimates",
     "State of Alaska government work (no license named)", "https://live.laborstats.alaska.gov/"),
    ("id_sde_all_staff_salary_summary_2024_25", "other", "Idaho State Department of Education (public school finance, staff salaries)", "direct",
     "https://www.sde.idaho.gov/wp-content/uploads/2025/12/2024-2025-All-Staff-Salary-Summary.xlsx", None,
     "https://www.sde.idaho.gov/finance/",
     "State of Idaho government work (no license named)", "https://www.sde.idaho.gov/"),
    ("va_doe_superintendents_annual_report_table_19", "other", "Virginia Department of Education (Superintendent's Annual Report, table 19) (data.virginia.gov)", "direct",
     "https://data.virginia.gov/dataset/eb607c72-3a05-410e-8e6b-814dc708cd55/resource/0445c89a-02dc-4b66-8e0b-f157d5839c2b/download/table19-fy22.xlsx", None,
     "https://data.virginia.gov/dataset/total-instructional-positions-and-average-annual-salaries-2022",
     "License not specified (portal metadata)", "https://data.virginia.gov"),
    ("va_doe_superintendents_annual_report_table_1", "other", "Virginia Department of Education (Superintendent's Annual Report, table 1) (data.virginia.gov)", "direct",
     "https://data.virginia.gov/dataset/b320b8b2-3d2a-4dbc-8a0c-da9def4cc7f4/resource/91f614f1-cf32-4511-92cb-e99f0c2be91b/download/2022-23-table-1.xlsx", None,
     "https://data.virginia.gov/dataset/superintendent-s-annual-report-membership-2022-2023",
     "License not specified (portal metadata)", "https://data.virginia.gov"),
    ("ct_mill_rates", "other", "Connecticut Office of Policy and Management (data.ct.gov)", "socrata",
     soc("data.ct.gov", "emyx-j53e"), None,
     page("data.ct.gov", "emyx-j53e"),
     "Public Domain (portal metadata)", page("data.ct.gov", "emyx-j53e")),
    ("de_medicaid_enrollment", "health", "Delaware Department of Health and Social Services (data.delaware.gov)", "socrata",
     soc("data.delaware.gov", "xhfg-cwx7"), None,
     page("data.delaware.gov", "xhfg-cwx7"),
     "Public Domain (portal metadata)", page("data.delaware.gov", "xhfg-cwx7")),
    ("ny_dcjs_adult_arrests_by_county", "other", "New York State Division of Criminal Justice Services (data.ny.gov)", "socrata",
     soc("data.ny.gov", "rikd-mt35"), None,
     page("data.ny.gov", "rikd-mt35"),
     "data.ny.gov terms of use (no license field)", page("data.ny.gov", "rikd-mt35")),
    ("cms_nhe_projections_health_insurance_enrollment", "health", "CMS Office of the Actuary (National Health Expenditure Projections, table 17)", "zip",
     "https://www.cms.gov/files/zip/nhe-projections-tables.zip", "Table17 Health Insurance Enrollment and Enrollment Growth Rates.xlsx",
     "https://www.cms.gov/data-research/statistics-trends-and-reports/national-health-expenditure-data/projected", *FED),
    ("cdc_household_pulse_anxiety_depression", "health", "CDC NCHS (data.cdc.gov)", "socrata",
     soc("data.cdc.gov", "8pt5-q6wp"), None,
     page("data.cdc.gov", "8pt5-q6wp"), *SOC_FED),
    ("nydoh_birth_defect_prevalence", "health", "New York State Department of Health (health.data.ny.gov)", "socrata",
     soc("health.data.ny.gov", "mz8x-255x"), None,
     page("health.data.ny.gov", "mz8x-255x"),
     "See Terms of Use (portal metadata)", page("health.data.ny.gov", "mz8x-255x")),
    ("de_influenza_vaccinations", "health", "Delaware Department of Health and Social Services (data.delaware.gov)", "socrata",
     soc("data.delaware.gov", "db7v-avfm"), None,
     page("data.delaware.gov", "db7v-avfm"),
     "data.delaware.gov terms of use (no license field)", page("data.delaware.gov", "db7v-avfm")),
    ("md_births_and_birth_rates", "health", "Maryland Department of Health (opendata.maryland.gov)", "socrata",
     soc("opendata.maryland.gov", "jc6h-tmg9"), None,
     page("opendata.maryland.gov", "jc6h-tmg9"),
     "opendata.maryland.gov terms of use (no license field)", page("opendata.maryland.gov", "jc6h-tmg9")),
    ("census_state_wealth_tables_2023", "other", "U.S. Census Bureau (Wealth of Households, state-level wealth tables 2023)", "direct",
     CENSUS + "demo/tables/wealth/2023/wealth-asset-ownership/state_wealth_tables_dy2023.xlsx", None,
     "https://www.census.gov/topics/income-poverty/wealth.html", *FED),
    ("census_cps_educational_attainment_2024_table_3", "other", "U.S. Census Bureau (Educational Attainment in the United States: 2024, CPS detailed table 3)", "direct",
     CENSUS + "demo/tables/educational-attainment/2024/cps-detailed-tables/attain03_2024.xlsx", None,
     "https://www.census.gov/topics/education/educational-attainment.html", *FED),
]

KEYS = ("id", "domain", "publisher", "kind", "url", "member", "landing_page", "license", "license_url")


def records():
    return [dict(zip(KEYS, s)) for s in SOURCES]


def second_round(sid: str) -> bool:
    """No source here is of fresh dev's second round (gen.py asks, to pick a round's rule, budget and log)."""
    return False


def third_round(sid: str) -> bool:
    """Every source here is of the third round: six candidates a workbook, four of them aggregates over a set of
    lines, three worded tersely."""
    return True

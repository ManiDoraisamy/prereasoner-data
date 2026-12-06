"""The source list of the judge half of the third round (2026-11-30) and of the fourth (2026-12-05), split and moved
here as the third round's was: one entry per workbook, in the format of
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


def state(name, home):
    return (f"State of {name} government work (no license named)", home)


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
    # ---------------- fourth round (2026-12-05): its judge half, split from fresh dev's fourth round by workbook (work/fourth_round_split.json) ----------------
    ("eia_refinery_capacity_by_refinery_2026", "other", "U.S. Energy Information Administration (Refinery Capacity Report 2026, capacity by individual refinery)", "direct",
     "https://www.eia.gov/petroleum/refinerycapacity/refcap26.xlsx", None,
     "https://www.eia.gov/petroleum/refinerycapacity/", *FED),
    ("epa_smm_facts_and_figures_historical_1960_2018", "other", "U.S. EPA (Advancing Sustainable Materials Management: Facts and Figures, summary data 1960-2018)", "direct",
     "https://www.epa.gov/sites/default/files/2021-01/historical_ff_data_1960-2018_12312020.xlsx", None,
     "https://www.epa.gov/facts-and-figures-about-materials-waste-and-recycling/studies-summary-tables-and-data-related", *FED),
    ("faa_ga_part135_survey_cy2024_chapter_5", "other", "FAA (General Aviation and Part 135 Activity Survey CY 2024, chapter 5: fuel consumption)", "direct",
     "https://www.faa.gov/data_research/aviation_data_statistics/general_aviation/cy2024/2024GASurveyCh5.xlsx", None,
     "https://www.faa.gov/data_research/aviation_data_statistics/general_aviation/cy2024", *FED),
    ("nsf_fss_fy2024_table_17", "other", "NSF NCSES (Survey of Federal Science and Engineering Support to Universities, Colleges, and Nonprofit Institutions FY 2024, table 17)", "direct",
     "https://ncses.nsf.gov/pubs/nsf26320/assets/data-tables/tables/nsf26320-tab017.xlsx", None,
     "https://ncses.nsf.gov/surveys/federal-support-survey", *FED),
    ("doe_afdc_crude_oil_imports_by_country", "other", "U.S. Department of Energy (Alternative Fuels Data Center, U.S. crude oil imports by country of origin)", "direct",
     "https://afdc.energy.gov/files/u/data/data_source/10621/10621_crude_imports_2-3-26.xlsx", None,
     "https://afdc.energy.gov/data/10621", *FED),
    ("hrsa_health_center_hypertension_control_2019_2024", "health", "HRSA (data.hrsa.gov, Health Center Hypertension Control Data 2019-2024, UDS)", "direct",
     "https://data.hrsa.gov/DataDownload/StaticDocuments/Hypertension_NHCI_UDS_2019-2024.xlsx", None,
     "https://data.hrsa.gov/data/download", *FED),
    ("hrsa_star_lrp_applicant_metrics_fy2025", "health", "HRSA (data.hrsa.gov, STAR Loan Repayment Program applicant metrics FY 2025)", "direct",
     "https://data.hrsa.gov/DataDownload/StaticDocuments/FY2025%20STAR%20LRP%20Program%20Applicant%20Metrics.xlsx", None,
     "https://data.hrsa.gov/data/download", *FED),
    ("va_compensation_and_pension_by_state_fy2019", "other", "U.S. Department of Veterans Affairs (NCVAS special reports, Compensation and Pension by State FY 2019)", "direct",
     "https://www.va.gov/vetdata/docs/SpecialReports/Comp_n_Pen_by_State_2019.xlsx", None,
     "https://www.va.gov/vetdata/report.asp", *FED),
    ("acf_ccdf_fy2023_data_tables_final", "other", "HHS ACF Office of Child Care (FY 2023 CCDF Data Tables, final)", "direct",
     "https://acf.gov/system/files/documents/occ/FY2023-ccdf-data-tables-final.xlsx", None,
     "https://acf.gov/occ/data/fy-2023-ccdf-data-tables-final", *FED),
    ("hi_dbedt_monthly_economic_indicators_2026_10", "other", "Hawaii Department of Business, Economic Development and Tourism (Monthly Economic Indicators, data tables through October 2026)", "direct",
     "https://files.hawaii.gov/dbedt/economic/data_reports/mei/mei-10p-2026.xlsx", None,
     "https://dbedt.hawaii.gov/economic/mei/", *state("Hawaii", "https://dbedt.hawaii.gov/")),
    ("nc_dhhs_medicaid_enrollment_by_county_and_budget_group_sfy2025", "health", "North Carolina Department of Health and Human Services, NC Medicaid (enrollment reports, SFY 2025 annual unduplicated enrollment by county and budget group)", "direct",
     "https://medicaid.ncdhhs.gov/sfy2025annualunduplicatedenrollmentcountsbycountyandbudgetgroupver0xlsx/download?attachment", None,
     "https://medicaid.ncdhhs.gov/reports/nc-medicaid-enrollment-reports", *state("North Carolina", "https://medicaid.ncdhhs.gov/")),
    ("nc_dhhs_medicaid_annual_report_tables_sfy2025", "health", "North Carolina Department of Health and Human Services, NC Medicaid (annual report tables, SFY 2025)", "direct",
     "https://medicaid.ncdhhs.gov/state-fiscal-year-2025-annual-report-tablesjuly-1-2024-june-30-2025/download?attachment", None,
     "https://medicaid.ncdhhs.gov/reports/annual-reports-and-tables", *state("North Carolina", "https://medicaid.ncdhhs.gov/")),
    ("nc_dor_sales_and_use_tax_monthly_2026_09", "other", "North Carolina Department of Revenue (monthly state sales and use tax gross collections and taxable sales, September 2026)", "direct",
     "https://www.ncdor.gov/documents/reports/monthly-report-state-sales-and-use-tax-gross-collections-and-taxable-sales-september-2026xlsx/open", None,
     "https://www.ncdor.gov/news/reports-and-statistics/monthly-sales-and-use-tax-statistics/monthly-state-sales-and-use-tax-statistics-september-2026",
     *state("North Carolina", "https://www.ncdor.gov/")),
    ("nj_taxation_directors_ratio_history", "other", "New Jersey Department of the Treasury, Division of Taxation (local property tax, Director's ratio history)", "direct",
     "https://www.nj.gov/treasury/taxation/lpt/tev/DirRatios.xlsx", None,
     "https://www.nj.gov/treasury/taxation/lpt/statdata.shtml", *state("New Jersey", "https://www.nj.gov/treasury/taxation/")),
    ("oh_odjfs_lmi_long_term_industry_projections_2032", "other", "Ohio Department of Job and Family Services, Labor Market Information (Ohio Job Outlook 2022-2032, long-term industry tables)", "direct",
     "https://ohiolmi.com/_docs/PROJ/Ohio/IndOH32.xlsx", None,
     "https://ohiolmi.com/", *state("Ohio", "https://jfs.ohio.gov/")),
    ("nv_tax_taxable_sales_2026_09", "other", "Nevada Department of Taxation (taxable sales statistics, September 2026)", "direct",
     "https://tax.nv.gov/wp-content/uploads/2026/11/Sept2026-Taxable-Sales-Statistics_Snapshot-1.xlsx", None,
     "https://tax.nv.gov/news-publications/statistics/", *state("Nevada", "https://tax.nv.gov/")),
    ("nv_tax_general_distribution_statistics_fy2026", "other", "Nevada Department of Taxation (general distribution statistics 2026)", "direct",
     "https://tax.nv.gov/wp-content/uploads/2026/07/Statistical_26_WEB.xlsx", None,
     "https://tax.nv.gov/news-publications/statistics/", *state("Nevada", "https://tax.nv.gov/")),
    ("nd_tax_taxable_sales_and_purchases", "other", "North Dakota Office of State Tax Commissioner (sales and use tax statistics, taxable sales and purchases)", "direct",
     "https://www.tax.nd.gov/sites/default/files/documents/Data/taxable-sales-and-purchases-excel.xlsx", None,
     "https://www.tax.nd.gov/data", *state("North Dakota", "https://www.tax.nd.gov/")),
    ("or_oha_hospital_financial_summary_2025", "health", "Oregon Health Authority (hospital audited financials, 2025 FR-3 summary)", "direct",
     "https://www.oregon.gov/oha/HPA/ANALYTICS/HospitalReporting/2025%20FR-3%20Summary.xlsx", None,
     "https://www.oregon.gov/oha/HPA/ANALYTICS/Pages/Hospital-Audited-Financials.aspx", *state("Oregon", "https://www.oregon.gov/oha")),
    ("ms_dor_gross_retail_sales_by_county_2026_10", "other", "Mississippi Department of Revenue (gross retail sales by county totals, October 2026)", "direct",
     "https://www.dor.ms.gov/sites/default/files/statistics/stats_172summary1026_3COL.xlsx", None,
     "https://www.dor.ms.gov/forms-resources/statistics-publications/gross-retail-sales-county-totals", *state("Mississippi", "https://www.dor.ms.gov/")),
]

KEYS = ("id", "domain", "publisher", "kind", "url", "member", "landing_page", "license", "license_url")
FOURTH_ROUND_FROM = "eia_refinery_capacity_by_refinery_2026"     # the first source of the fourth round's judge half (2026-12-05)


def records():
    return [dict(zip(KEYS, s)) for s in SOURCES]


def second_round(sid: str) -> bool:
    """No source here is of fresh dev's second round (gen.py asks, to pick a round's rule, budget and log)."""
    return False


def third_round(sid: str) -> bool:
    """Whether a source is of the third round's judge half: six candidates a workbook, four of them aggregates over a
    set of lines, three worded tersely. The fourth round's took the same shape (fresh dev's gen.py aggregate_round)."""
    return not fourth_round(sid)


def fourth_round(sid: str) -> bool:
    """Whether a source is of the fourth round's judge half (2026-12-05)."""
    ids = [s[0] for s in SOURCES]
    return ids.index(sid) >= ids.index(FOURTH_ROUND_FROM)

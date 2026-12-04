# Demo rentals

Open **Properties** in the LeadPulse console to browse or edit these fictional listings. Select the same property under **New inquiry** to try its answers. Each scenario starts with sample rental terms and an application guide. The rents, dates, occupancy, features and approvals below are demo assumptions.

| Listing | Rental arrangement | Monthly rent | Move-in |
| --- | --- | --- | --- |
| Bay Laurel House, central Fremont | Six individually priced rooms in one house with written owner consent to sublet | $1,195 to $1,695 per room | Four rooms open February 1, 2027 |
| Creekside Condo, Boulder | 817 sq ft, one bedroom and one shared bath. The incoming roommate gets the bedroom and the existing roommate uses a sleeping nook in the living area. | $1,250 incoming share, $950 existing share | February 1, 2027 |
| Mission Oak House, Warm Springs in Fremont | 3 bedrooms and 2 bathrooms in a detached home leased directly from the owner to one tenant | $3,850 for the whole house | February 1, 2027 |

### Bay Laurel room schedule

| Room | Approx. size & notes | Monthly rent | Bathroom | Demo availability |
| --- | --- | ---: | --- | --- |
| Master Suite | ~260 sq ft upstairs, walk-in closet, dual windows | $1,695 | Private en suite | Open |
| Standard Room 1 | ~115 sq ft interior, reach-in closet | $1,195 | Hall bath shared by Standard Rooms 1–3 | Occupied |
| Standard Room 2 | ~125 sq ft front-facing, single window, reach-in closet | $1,250 | Hall bath shared by Standard Rooms 1–3 | Open |
| Standard Room 3 | ~150 sq ft corner, double closet, two side-yard windows | $1,325 | Hall bath shared by Standard Rooms 1–3 | Open |
| Extended Room 1 | ~175 sq ft rear addition, patio door | $1,395 | Rear bath shared by Extended Rooms 1–2 | Occupied |
| Extended Room 2 | ~195 sq ft quiet rear corner, storage nook, yard view | $1,450 | Rear bath shared by Extended Rooms 1–2 | Open |

All tenants share the laundry room, kitchen, refrigerator, common-area cabinets, two driveway spots and legal street parking. Parking is first come, first served. The landlord pays for Xfinity Wi-Fi and garbage. Tenants in occupied rooms split actual water, electricity and gas charges equally.

### Fremont and Bay Area checks

- BART confirms Fremont and Warm Springs / South Fremont stations. The 12-minute walk in the Bay Laurel listing is a demo estimate. [Fremont Station](https://www.bart.gov/stations/frmt), [Warm Springs / South Fremont Station](https://www.bart.gov/stations/warm)
- A real six-room rental would need address-specific confirmation of allowed use, occupancy, fire safety and permits for the two extended sleeping rooms. The fictional Bay Laurel scenario assumes the sleeping rooms are approved. [Fremont municipal code](https://www.fremont.gov/government/departments/city-clerk/municipal-code), [Fremont Building & Safety](https://www.fremont.gov/government/departments/building-safety/building-safety-faqs)
- Fremont offers rent review for covered rentals when proposed increases exceed 5% within 12 months. The city lists exclusions, so confirm coverage for the particular room-by-room setup and use the applicable notice. [Fremont Rent Review](https://www.fremont.gov/government/departments/housing/rent-review-program), [Fremont guidance on exemptions](https://www.fremont.gov/home/showpublisheddocument/11523/637994874741630000#page=7)
- Alameda County Water District serves Fremont. The city directs residential garbage, recycling and compost service through Republic Services. [Alameda County Water District](https://www.acwd.org/117/Starting-Stopping-Service), [Fremont waste services](https://www.fremont.gov/government/departments/environmental-services/recycling-compost-garbage)

### California checks

- For a real sublease, review the main lease, obtain written owner consent where required and put the room, term, rent, payment recipient, shared areas and utility allocation in the signed agreement. For both California demos, the sample refundable deposit equals one month's rent and the application fee is zero. California generally limits deposits to one month's rent and requires an accounting within 21 days. Check the current security-deposit rules for move-in and move-out photos and the required return method. [California DRE on subleasing](https://www.dre.ca.gov/Publications/ResourceGuidebook/gb08_living.html), [California Courts on deposits](https://selfhelp.courts.ca.gov/guide-security-deposits-california), [2026 California DRE legislative updates](https://www.dre.ca.gov/Newsroom/DRE_Updates/2026_05_06_EOY_Bill_Summaries_2025.html)
- Confirm the disclosures for the actual property and tenancy, including bed bugs, mold, flood hazards when applicable, lead-based paint for most pre-1978 housing, and any required Tenant Protection Act notice. Bay Laurel House was built in 1969, so its packet includes a lead-based paint disclosure. Both California houses include a working stove and refrigerator. [California DRE tenant guide](https://dre.ca.gov/Publications/ResourceGuidebook/index.html), [2026 appliance requirements](https://www.dre.ca.gov/Newsroom/DRE_Updates/2026_05_06_EOY_Bill_Summaries_2025.html)
- Apply written screening criteria consistently, consider lawful income and rental assistance, and review the applicant's portion of rent when a subsidy applies. If credit is screened for a subsidized applicant, California requires an opportunity to offer alternative evidence of ability to pay. [California Civil Rights Department](https://calcivilrights.ca.gov/wp-content/uploads/sites/32/2020/02/SourceofIncomeFAQ_ENG.pdf)

### Boulder checks

The owner generally needs a long-term rental license. Confirm building and condo association approval and the applicable occupancy, room-use and life-safety rules before relying on the living-area sleeping arrangement for an actual unit. [Boulder rental licensing](https://bouldercolorado.gov/services/rental-housing-licensing-long-term), [Boulder occupancy guidance](https://bouldercolorado.gov/occupancy-limits)

### Customizing the demos

Use **Properties** for live listing edits. To revise the starting profile and regenerate its sample PDFs, edit the property's JSON in [documents/properties](../documents/properties/) and run `make packets`. Keep the room table, rent summary and availability in sync if you change a room's rate or status. Other choices you can customize include the neighborhood, move-in date, lease length, deposit, pets and parking.

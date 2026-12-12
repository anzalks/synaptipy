# Repository Coverage

[Full report](https://htmlpreview.github.io/?https://github.com/anzalks/synaptipy/blob/python-coverage-comment-action-data/htmlcov/index.html)

| Name                                                                |    Stmts |     Miss |   Cover |   Missing |
|-------------------------------------------------------------------- | -------: | -------: | ------: | --------: |
| src/synaptipy/\_\_init\_\_.py                                       |        5 |        0 |    100% |           |
| src/synaptipy/application/\_\_init\_\_.py                           |        1 |        0 |    100% |           |
| src/synaptipy/application/cli/\_\_init\_\_.py                       |        2 |        0 |    100% |           |
| src/synaptipy/application/cli/main.py                               |       77 |        1 |     99% |       101 |
| src/synaptipy/application/controllers/\_\_init\_\_.py               |        6 |        0 |    100% |           |
| src/synaptipy/application/controllers/live\_analysis\_controller.py |       65 |        0 |    100% |           |
| src/synaptipy/application/data\_loader.py                           |       99 |        0 |    100% |           |
| src/synaptipy/application/gui/\_\_init\_\_.py                       |        1 |        0 |    100% |           |
| src/synaptipy/application/gui/analysis\_tabs/\_\_init\_\_.py        |        3 |        0 |    100% |           |
| src/synaptipy/application/gui/dialogs/\_\_init\_\_.py               |        0 |        0 |    100% |           |
| src/synaptipy/application/gui/dialogs/plugin\_draft\_dialog.py      |       70 |       12 |     83% |61-64, 85-93 |
| src/synaptipy/application/gui/dialogs/protocol\_map\_dialog.py      |      164 |       15 |     91% |134, 141, 144, 151, 155, 177-179, 203, 227-232 |
| src/synaptipy/application/gui/explorer/\_\_init\_\_.py              |        2 |        0 |    100% |           |
| src/synaptipy/application/gui/explorer/toolbar.py                   |       80 |        0 |    100% |           |
| src/synaptipy/application/gui/widgets/\_\_init\_\_.py               |        0 |        0 |    100% |           |
| src/synaptipy/application/plugin\_drafts/\_\_init\_\_.py            |        0 |        0 |    100% |           |
| src/synaptipy/application/plugin\_drafts/sandbox.py                 |       97 |       72 |     26% |23-25, 34-35, 39-43, 47-67, 71-79, 84-97, 102-126, 131-165 |
| src/synaptipy/application/plugin\_drafts/server.py                  |       54 |        7 |     87% |39-41, 155-158 |
| src/synaptipy/application/plugin\_drafts/store.py                   |       96 |       10 |     90% |26, 51, 54, 66, 87-89, 117-118, 139 |
| src/synaptipy/application/plugin\_drafts/worker.py                  |      257 |       44 |     83% |52, 56, 60, 66, 68, 70, 78, 81-83, 88, 93, 95, 97, 100, 109, 113, 122, 128, 134, 149, 152, 159, 162, 168, 182, 184, 186, 188, 191, 197-203, 240, 279, 312, 314, 318, 328-329, 348, 357-359 |
| src/synaptipy/application/services/\_\_init\_\_.py                  |        0 |        0 |    100% |           |
| src/synaptipy/application/services/data\_loader\_service.py         |       88 |        3 |     97% |119-120, 153 |
| src/synaptipy/application/services/methods\_generator.py            |       42 |        1 |     98% |        46 |
| src/synaptipy/application/services/parameter\_templates.py          |       61 |        7 |     89% | 33, 42-47 |
| src/synaptipy/application/session\_manager.py                       |      216 |        2 |     99% |     92-93 |
| src/synaptipy/core/\_\_init\_\_.py                                  |        2 |        0 |    100% |           |
| src/synaptipy/core/analysis/\_\_init\_\_.py                         |       16 |        0 |    100% |           |
| src/synaptipy/core/analysis/batch\_engine.py                        |     1176 |      138 |     88% |123, 134, 146, 156, 189, 193, 197-198, 204-205, 231, 239, 250, 255, 402-403, 406-408, 430-436, 980, 988, 1002, 1012-1019, 1021-1022, 1044-1054, 1070, 1076-1087, 1122, 1128, 1166, 1188, 1212, 1221-1222, 1271-1272, 1446-1447, 1449, 1497-1499, 1532-1533, 1543-1544, 1605, 1662, 1677, 1725-1727, 1761-1763, 1811-1813, 1830, 1833-1845, 1861-1865, 1871-1875, 1894-1895, 1920-1922, 1953-1955, 1975-1976, 2023-2025, 2130, 2132-2133, 2140, 2146, 2152-2165, 2177, 2180-2182, 2216-2228, 2231-2243, 2294-2296, 2428, 2465, 2472-2484, 2487-2499, 2513, 2515, 2548-2550, 2554-2555, 2560-2562, 2597, 2599, 2644 |
| src/synaptipy/core/analysis/contracts.py                            |       51 |        1 |     98% |        70 |
| src/synaptipy/core/analysis/cross\_file\_utils.py                   |      234 |        1 |     99% |       388 |
| src/synaptipy/core/analysis/epoch\_manager.py                       |      109 |        3 |     97% |54, 302, 308 |
| src/synaptipy/core/analysis/evoked\_responses.py                    |     1101 |       49 |     96% |308-310, 401-402, 500, 504, 647-648, 657, 664, 789, 796-797, 800-823, 844-845, 1126, 1141, 1199, 1578, 1722, 1728, 1741, 1814-1816, 2163, 2297, 2303, 2346, 2352, 2354, 2379-2384, 3071, 3094 |
| src/synaptipy/core/analysis/firing\_dynamics.py                     |      320 |        1 |     99% |       705 |
| src/synaptipy/core/analysis/passive\_properties.py                  |      905 |       27 |     97% |59, 192, 297, 312, 419-423, 460, 826-830, 942-943, 1098, 1170, 1263, 1300-1301, 2154-2157, 2543 |
| src/synaptipy/core/analysis/preprocessing.py                        |       76 |       38 |     50% |23-34, 68, 70-72, 74-77, 83, 124-127, 142-146, 161-163, 176-180, 200-203 |
| src/synaptipy/core/analysis/registry.py                             |      130 |        2 |     98% |   195-199 |
| src/synaptipy/core/analysis/single\_spike.py                        |      607 |       30 |     95% |202-203, 519, 550, 594, 600, 652, 680, 810-816, 882, 891-893, 900, 962, 968, 1217-1223, 1358-1360, 1388-1390, 1533 |
| src/synaptipy/core/analysis/synaptic\_events.py                     |     3157 |      204 |     94% |86, 386-387, 402, 405, 495, 513, 526, 547-548, 590, 595, 602, 682, 689, 703, 731, 744, 748, 765-772, 898, 922-925, 940, 1005, 1018, 1028, 1148-1157, 1173, 1207, 1294, 1359, 1513, 1532-1533, 1540, 1561, 1593, 1620, 1649, 1655, 1732-1738, 1759, 1790, 1854, 1858-1861, 1866, 1986, 1996-2001, 2003, 2022-2023, 2076, 2090, 2267-2268, 2377, 2405-2406, 2489, 2513, 2560-2561, 2588, 2718-2719, 2726-2740, 2770-2783, 2832, 2871-2872, 2935, 2966-2967, 2993-2997, 3038-3039, 3068, 3073, 3093, 3164, 3178, 3223, 3269, 3278-3279, 3382, 3396, 3629, 3768-3770, 4121, 4124-4148, 4314, 4361, 4400, 4444, 4514, 4565, 4595, 4671, 4733-4740, 4760, 4769, 4808, 4966-4969, 5106-5107, 5134-5135, 5153, 5156, 5166-5170, 5212-5224, 5849, 5856, 5877, 5915, 5971, 6030, 6101-6103, 6151, 6369 |
| src/synaptipy/core/artifact\_subtraction.py                         |      673 |       80 |     88% |71, 73, 75, 77, 81-85, 90, 105, 122, 124-129, 144, 156-160, 206, 226, 238, 252, 259, 276, 305, 355, 360-361, 430-432, 454, 501, 504-507, 510, 524, 529, 542, 560, 572, 577, 581, 620, 694, 697, 699, 709, 725-729, 761-764, 780-782, 838, 846-847, 860, 865, 871, 918, 939, 1014, 1019, 1025-1026, 1051, 1080-1081 |
| src/synaptipy/core/averaging.py                                     |       32 |        1 |     97% |        46 |
| src/synaptipy/core/constants.py                                     |       15 |        0 |    100% |           |
| src/synaptipy/core/data\_model.py                                   |      310 |        7 |     98% |142, 144, 161-163, 304, 329 |
| src/synaptipy/core/error\_handler.py                                |       77 |        1 |     99% |       138 |
| src/synaptipy/core/processing\_pipeline.py                          |      208 |       12 |     94% |184, 197, 289-300, 356-357 |
| src/synaptipy/core/protocols.py                                     |      191 |        2 |     99% |   296-297 |
| src/synaptipy/core/results.py                                       |      149 |        0 |    100% |           |
| src/synaptipy/core/signal\_processor.py                             |      463 |        8 |     98% |203-204, 214, 232, 242, 251, 507, 517 |
| src/synaptipy/core/source\_interfaces.py                            |        2 |        0 |    100% |           |
| src/synaptipy/core/trial\_qc.py                                     |       32 |        1 |     97% |        47 |
| src/synaptipy/infrastructure/\_\_init\_\_.py                        |        1 |        0 |    100% |           |
| src/synaptipy/infrastructure/exporters/\_\_init\_\_.py              |        2 |        0 |    100% |           |
| src/synaptipy/infrastructure/exporters/csv\_exporter.py             |      531 |       19 |     96% |22-23, 60-61, 298, 450, 453-454, 456, 911-913, 922, 927, 929, 959-961, 980 |
| src/synaptipy/infrastructure/exporters/nwb\_exporter.py             |      679 |      115 |     83% |36-37, 66, 109-127, 300, 304, 324-325, 339, 342-349, 351, 366, 369, 371, 376, 378, 390, 397, 400, 431-434, 436, 461-464, 471-499, 503, 623, 658, 687-688, 734-735, 820-821, 850, 893-894, 897, 972, 991-993, 1022-1023, 1057-1059, 1069-1071, 1144-1159, 1167-1168, 1331-1332, 1346, 1377-1378, 1398-1399, 1406-1409 |
| src/synaptipy/infrastructure/file\_readers/\_\_init\_\_.py          |        2 |        0 |    100% |           |
| src/synaptipy/infrastructure/file\_readers/abf\_reader.py           |        0 |        0 |    100% |           |
| src/synaptipy/infrastructure/file\_readers/format\_support.py       |       12 |        0 |    100% |           |
| src/synaptipy/infrastructure/file\_readers/heka\_reader.py          |      549 |      192 |     65% |161-174, 185-186, 194, 196, 205, 262-267, 276-279, 283, 320, 364, 373-447, 460, 464-467, 476-502, 515, 528-545, 559-613, 623, 634-637, 639-640, 689, 692, 711, 713, 719-742, 748, 792 |
| src/synaptipy/infrastructure/file\_readers/neo\_adapter.py          |     1054 |      179 |     83% |60-61, 194, 197, 204, 208, 214, 222-223, 229, 234-239, 245, 249, 285, 298-300, 343, 368, 396-398, 408-410, 466, 469, 475, 479, 525, 528, 664-667, 701-702, 741-758, 774-777, 802, 815-825, 828, 903, 923, 935, 943, 945, 959, 964, 971, 977-979, 983, 988-989, 993-994, 997, 999, 1001, 1025-1026, 1042-1048, 1052, 1055, 1081, 1098, 1110-1111, 1148-1149, 1156-1164, 1168, 1174, 1194, 1198, 1212, 1218-1225, 1227, 1231, 1233, 1297-1298, 1324, 1397-1408, 1410-1411, 1420-1423, 1456, 1518-1521, 1544-1545, 1628, 1652, 1680-1685, 1726-1727, 1736-1738, 1781-1782, 1784, 1808-1812, 1864-1867, 1909, 1911 |
| src/synaptipy/infrastructure/file\_readers/neo\_source\_handle.py   |       69 |        7 |     90% |43-47, 60-61 |
| src/synaptipy/infrastructure/neo\_patches.py                        |      161 |        7 |     96% |79-80, 93-94, 135-139, 201 |
| src/synaptipy/shared/\_\_init\_\_.py                                |       16 |        0 |    100% |           |
| src/synaptipy/shared/constants.py                                   |       11 |        0 |    100% |           |
| src/synaptipy/shared/cursor\_manager.py                             |      257 |       34 |     87% |39, 55-56, 76, 79, 81, 109, 124-132, 176-183, 201, 203, 207, 219, 240, 245, 249, 259, 272, 286-287 |
| src/synaptipy/shared/data\_cache.py                                 |      154 |        1 |     99% |        55 |
| src/synaptipy/shared/error\_handling.py                             |       20 |        0 |    100% |           |
| src/synaptipy/shared/logging\_config.py                             |       88 |        4 |     95% |121-122, 153-154 |
| src/synaptipy/shared/scroll\_settings.py                            |       53 |        1 |     98% |        93 |
| src/synaptipy/shared/utils.py                                       |       84 |        6 |     93% |     80-85 |
| src/synaptipy/shared/xlsx\_exporter.py                              |       97 |        7 |     93% |73, 80-81, 95-96, 115, 117 |
| src/synaptipy/templates/\_\_init\_\_.py                             |        0 |        0 |    100% |           |
| src/synaptipy/templates/plugin\_template.py                         |       13 |        0 |    100% |           |
| **TOTAL**                                                           | **15375** | **1352** | **91%** |           |


## Setup coverage badge

Below are examples of the badges you can use in your main branch `README` file.

### Direct image

[![Coverage badge](https://raw.githubusercontent.com/anzalks/synaptipy/python-coverage-comment-action-data/badge.svg)](https://htmlpreview.github.io/?https://github.com/anzalks/synaptipy/blob/python-coverage-comment-action-data/htmlcov/index.html)

This is the one to use if your repository is private or if you don't want to customize anything.

### [Shields.io](https://shields.io) Json Endpoint

[![Coverage badge](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/anzalks/synaptipy/python-coverage-comment-action-data/endpoint.json)](https://htmlpreview.github.io/?https://github.com/anzalks/synaptipy/blob/python-coverage-comment-action-data/htmlcov/index.html)

Using this one will allow you to [customize](https://shields.io/endpoint) the look of your badge.
It won't work with private repositories. It won't be refreshed more than once per five minutes.

### [Shields.io](https://shields.io) Dynamic Badge

[![Coverage badge](https://img.shields.io/badge/dynamic/json?color=brightgreen&label=coverage&query=%24.message&url=https%3A%2F%2Fraw.githubusercontent.com%2Fanzalks%2Fsynaptipy%2Fpython-coverage-comment-action-data%2Fendpoint.json)](https://htmlpreview.github.io/?https://github.com/anzalks/synaptipy/blob/python-coverage-comment-action-data/htmlcov/index.html)

This one will always be the same color. It won't work for private repos. I'm not even sure why we included it.

## What is that?

This branch is part of the
[python-coverage-comment-action](https://github.com/marketplace/actions/python-coverage-comment)
GitHub Action. All the files in this branch are automatically generated and may be
overwritten at any moment.
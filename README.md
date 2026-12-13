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
| src/synaptipy/application/gui/dialogs/plugin\_draft\_dialog.py      |       70 |        4 |     94% |     61-64 |
| src/synaptipy/application/gui/dialogs/protocol\_map\_dialog.py      |      170 |        1 |     99% |       153 |
| src/synaptipy/application/gui/explorer/\_\_init\_\_.py              |        2 |        0 |    100% |           |
| src/synaptipy/application/gui/explorer/toolbar.py                   |       80 |        0 |    100% |           |
| src/synaptipy/application/gui/widgets/\_\_init\_\_.py               |        0 |        0 |    100% |           |
| src/synaptipy/application/plugin\_drafts/\_\_init\_\_.py            |        0 |        0 |    100% |           |
| src/synaptipy/application/plugin\_drafts/sandbox.py                 |       97 |        1 |     99% |       123 |
| src/synaptipy/application/plugin\_drafts/server.py                  |       54 |        7 |     87% |39-41, 155-158 |
| src/synaptipy/application/plugin\_drafts/store.py                   |       96 |       10 |     90% |26, 51, 54, 66, 87-89, 117-118, 139 |
| src/synaptipy/application/plugin\_drafts/worker.py                  |      257 |       15 |     94% |66, 88, 93, 95, 97, 100, 109, 113, 134, 168, 240, 279, 318, 328-329 |
| src/synaptipy/application/services/\_\_init\_\_.py                  |        0 |        0 |    100% |           |
| src/synaptipy/application/services/data\_loader\_service.py         |       88 |        3 |     97% |119-120, 153 |
| src/synaptipy/application/services/methods\_generator.py            |       42 |        1 |     98% |        74 |
| src/synaptipy/application/services/parameter\_templates.py          |       61 |        7 |     89% | 33, 42-47 |
| src/synaptipy/application/session\_manager.py                       |      216 |        2 |     99% |     92-93 |
| src/synaptipy/core/\_\_init\_\_.py                                  |        2 |        0 |    100% |           |
| src/synaptipy/core/analysis/\_\_init\_\_.py                         |       17 |        0 |    100% |           |
| src/synaptipy/core/analysis/batch\_engine.py                        |     1310 |      111 |     92% |123, 156, 189, 193, 204-205, 255, 264-265, 277, 342, 349, 360-361, 375, 402, 415, 421, 425, 429, 586-587, 590-592, 614-620, 1191, 1199, 1213, 1223-1230, 1232-1233, 1255-1265, 1281, 1287-1298, 1333, 1339, 1377, 1399, 1423, 1432-1433, 1482-1483, 1657-1658, 1660, 1708-1710, 1743-1744, 1754-1755, 1816, 1873, 1888, 1936-1938, 1972-1974, 2022-2024, 2055-2056, 2105-2106, 2186-2187, 2234-2236, 2348, 2350-2351, 2358, 2364, 2373-2374, 2395, 2449-2461, 2517-2519, 2651, 2688, 2695-2707, 2710-2722, 2736, 2738, 2771-2773, 2777-2778, 2783-2785, 2820, 2822, 2867 |
| src/synaptipy/core/analysis/contracts.py                            |       51 |        1 |     98% |        70 |
| src/synaptipy/core/analysis/cross\_file\_utils.py                   |      234 |        1 |     99% |       388 |
| src/synaptipy/core/analysis/epoch\_manager.py                       |      109 |        3 |     97% |54, 302, 308 |
| src/synaptipy/core/analysis/evoked\_responses.py                    |     1101 |       49 |     96% |308-310, 401-402, 500, 504, 647-648, 657, 664, 789, 796-797, 800-823, 844-845, 1126, 1141, 1199, 1578, 1722, 1728, 1741, 1814-1816, 2163, 2297, 2303, 2346, 2352, 2354, 2379-2384, 3071, 3094 |
| src/synaptipy/core/analysis/firing\_dynamics.py                     |      320 |        1 |     99% |       705 |
| src/synaptipy/core/analysis/ion\_channels/\_\_init\_\_.py           |        7 |        0 |    100% |           |
| src/synaptipy/core/analysis/ion\_channels/conditioning.py           |      197 |        6 |     97% |109, 127, 129, 156, 159-160 |
| src/synaptipy/core/analysis/ion\_channels/gating.py                 |      275 |        9 |     97% |41, 282, 318, 440, 453, 527, 546, 554, 620 |
| src/synaptipy/core/analysis/ion\_channels/kinetics.py               |      317 |       11 |     97% |74-75, 319, 353-354, 372-373, 533, 632-633, 669 |
| src/synaptipy/core/analysis/ion\_channels/models.py                 |      325 |        2 |     99% |  154, 361 |
| src/synaptipy/core/analysis/ion\_channels/registrations.py          |       33 |        0 |    100% |           |
| src/synaptipy/core/analysis/ion\_channels/unitary.py                |      302 |        5 |     98% |45, 243, 397, 424-425 |
| src/synaptipy/core/analysis/passive\_properties.py                  |      939 |       30 |     97% |59, 192, 297, 312, 419-423, 460, 826-830, 942-943, 1098, 1170, 1263, 1300-1301, 1833, 1836, 1849, 2197-2200, 2586 |
| src/synaptipy/core/analysis/preprocessing.py                        |      185 |        8 |     96% |221, 250, 253, 277-280, 284 |
| src/synaptipy/core/analysis/registry.py                             |      130 |        2 |     98% |   195-199 |
| src/synaptipy/core/analysis/single\_spike.py                        |      607 |       30 |     95% |202-203, 519, 550, 594, 600, 652, 680, 810-816, 882, 891-893, 900, 962, 968, 1217-1223, 1358-1360, 1388-1390, 1533 |
| src/synaptipy/core/analysis/synaptic\_events.py                     |     3157 |      177 |     94% |86, 386-387, 402, 405, 495, 513, 526, 547-548, 590, 595, 602, 682, 689, 703, 731, 744, 748, 765-772, 898, 922-925, 940, 1005, 1018, 1028, 1148-1157, 1173, 1207, 1294, 1359, 1513, 1532-1533, 1540, 1561, 1593, 1620, 1649, 1655, 1732-1738, 1759, 1790, 1854, 1858-1861, 1866, 1986, 1996-2001, 2003, 2022-2023, 2076, 2090, 2267-2268, 2377, 2489, 2513, 2560-2561, 2588, 2718-2719, 2740, 2832, 2871-2872, 2935, 2966-2967, 2993-2997, 3068, 3073, 3093, 3164, 3178, 3223, 3269, 3278-3279, 3382, 3396, 3629, 3768-3770, 4121, 4124-4148, 4314, 4361, 4400, 4444, 4514, 4565, 4595, 4671, 4733-4740, 4760, 4769, 4808, 4966-4969, 5106-5107, 5134-5135, 5153, 5156, 5166-5170, 5212-5224, 5849, 5856, 5877, 5915, 5971, 6030, 6101-6103, 6151, 6369 |
| src/synaptipy/core/artifact\_subtraction.py                         |      673 |       44 |     93% |206, 226, 238, 252, 259, 276, 305, 355, 360-361, 430-432, 454, 501, 504-507, 510, 524, 560, 572, 577, 581, 620, 694, 697, 699, 728-729, 761, 846-847, 860, 865, 871, 918, 939, 1014, 1019, 1025-1026, 1051 |
| src/synaptipy/core/averaging.py                                     |       32 |        1 |     97% |        46 |
| src/synaptipy/core/constants.py                                     |       15 |        0 |    100% |           |
| src/synaptipy/core/data\_model.py                                   |      311 |        7 |     98% |142, 144, 161-163, 305, 330 |
| src/synaptipy/core/error\_handler.py                                |       77 |        1 |     99% |       138 |
| src/synaptipy/core/processing\_pipeline.py                          |      222 |        2 |     99% |    77, 82 |
| src/synaptipy/core/protocols.py                                     |      198 |        2 |     99% |   317-318 |
| src/synaptipy/core/results.py                                       |      149 |        0 |    100% |           |
| src/synaptipy/core/signal\_processor.py                             |      463 |        8 |     98% |203-204, 214, 232, 242, 251, 507, 517 |
| src/synaptipy/core/source\_interfaces.py                            |        2 |        0 |    100% |           |
| src/synaptipy/core/trial\_qc.py                                     |       32 |        1 |     97% |        47 |
| src/synaptipy/infrastructure/\_\_init\_\_.py                        |        1 |        0 |    100% |           |
| src/synaptipy/infrastructure/exporters/\_\_init\_\_.py              |        2 |        0 |    100% |           |
| src/synaptipy/infrastructure/exporters/csv\_exporter.py             |      589 |       23 |     96% |22-23, 60-61, 298, 450, 453-454, 456, 912-914, 932, 995-997, 1006, 1011, 1013, 1043-1045, 1064 |
| src/synaptipy/infrastructure/exporters/nwb\_exporter.py             |      709 |       47 |     93% |36-37, 66, 109-127, 348-349, 351, 369, 785-786, 871-872, 1023, 1042-1044, 1073-1074, 1195-1210, 1218-1219, 1242, 1387-1388, 1402, 1433-1434, 1454-1455, 1462-1465 |
| src/synaptipy/infrastructure/file\_readers/\_\_init\_\_.py          |        2 |        0 |    100% |           |
| src/synaptipy/infrastructure/file\_readers/abf\_reader.py           |        0 |        0 |    100% |           |
| src/synaptipy/infrastructure/file\_readers/format\_support.py       |       12 |        0 |    100% |           |
| src/synaptipy/infrastructure/file\_readers/heka\_reader.py          |      549 |       50 |     91% |166, 185-186, 196, 205, 262-267, 276-279, 283, 320, 377-380, 384, 414, 460, 466-467, 479, 485, 488, 499-500, 515, 539, 560, 563, 589, 605, 608, 610, 612, 623, 634-637, 639-640, 689, 692, 711, 713, 792 |
| src/synaptipy/infrastructure/file\_readers/neo\_adapter.py          |     1155 |       70 |     94% |60-61, 285, 298-300, 396, 479, 525, 602, 711-714, 748-749, 821-824, 849, 872, 875, 950, 1006, 1035-1036, 1046, 1048, 1072-1073, 1145, 1195-1196, 1211, 1215, 1221, 1241, 1259, 1274, 1278, 1280, 1344-1345, 1371, 1444-1455, 1457-1458, 1467-1470, 1503, 1593-1594, 1677, 1857-1861, 1913-1916, 1991-1992 |
| src/synaptipy/infrastructure/file\_readers/neo\_source\_handle.py   |       69 |        7 |     90% |43-47, 60-61 |
| src/synaptipy/infrastructure/neo\_patches.py                        |      161 |        7 |     96% |79-80, 93-94, 135-139, 201 |
| src/synaptipy/shared/\_\_init\_\_.py                                |       16 |        0 |    100% |           |
| src/synaptipy/shared/constants.py                                   |       11 |        0 |    100% |           |
| src/synaptipy/shared/cursor\_manager.py                             |      257 |       22 |     91% |55-56, 76, 79, 126-132, 201, 203, 207, 219, 240, 245, 249, 259, 272, 286-287 |
| src/synaptipy/shared/data\_cache.py                                 |      154 |        1 |     99% |        55 |
| src/synaptipy/shared/error\_handling.py                             |       20 |        0 |    100% |           |
| src/synaptipy/shared/logging\_config.py                             |       88 |        4 |     95% |121-122, 153-154 |
| src/synaptipy/shared/scroll\_settings.py                            |       53 |        1 |     98% |        93 |
| src/synaptipy/shared/utils.py                                       |       84 |        6 |     93% |     80-85 |
| src/synaptipy/shared/xlsx\_exporter.py                              |       97 |        7 |     93% |73, 80-81, 95-96, 115, 117 |
| src/synaptipy/templates/\_\_init\_\_.py                             |        0 |        0 |    100% |           |
| src/synaptipy/templates/plugin\_template.py                         |       13 |        0 |    100% |           |
| **TOTAL**                                                           | **17326** |  **809** | **95%** |           |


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
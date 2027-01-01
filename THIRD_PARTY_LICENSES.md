# Drittanbieter-Lizenzen / Third-party licenses

Automatisch mit `scripts/generate_third_party_licenses.py` aus den CycloneDX-SBOMs erzeugt. Erfasst direkte und transitive Abhängigkeiten einschließlich Entwicklungs- und optionaler Plattformpakete sowie des Organisationsprofils. Drittanbieter behalten ihre jeweiligen Lizenzen. Die Paketquellen führen zur jeweiligen Version mit den Originalhinweisen.

## Lizenzentscheidungen (TW-468)

| Komponente / Version | Entscheidung und Pflichten | Primärquelle |
|---|---|---|
| elkjs 0.12.2 | Verwenden unter EPL-2.0 (angebotene Alternative GPL-3.0-or-later). Copyright © 2017, 2021 Kiel University and others. Unveränderte Bibliothek unter ihrer eigenen Lizenz weitergeben, Lizenzhinweise erhalten und den entsprechenden Quellcode verfügbar machen. | [npm-Paket 0.12.2](https://www.npmjs.com/package/elkjs/v/0.12.2), [EPL-Lizenz](https://github.com/kieler/elkjs/blob/master/LICENSE.md), [Quellcode](https://github.com/kieler/elkjs) |
| fuzzy 0.1.3 | Verwenden (MIT). Copyright (c) 2012 Matt York. Das ausgelieferte `LICENSE-MIT` und das alte `licenses`-Feld bestätigen MIT. | [npm-Paket 0.1.3](https://www.npmjs.com/package/fuzzy/v/0.1.3), [LICENSE-MIT](https://github.com/mattyork/fuzzy/blob/master/LICENSE-MIT) |
| khroma 2.1.0 | Verwenden (MIT). Copyright (c) 2019-present Fabio Spampinato, Andrew Maney. Die Datei `license` im npm-Paket enthält den MIT-Text. | [npm-Paket 2.1.0](https://www.npmjs.com/package/khroma/v/2.1.0), [Upstream](https://github.com/fabiospampinato/khroma) |
| caniuse-lite 1.0.30001826 | Verwenden (CC-BY-4.0). Namensnennung: caniuse-lite von Ben Briggs und den Browserslist-Mitwirkenden, basierend auf Can I use von Alexis Deveria und Mitwirkenden. Komprimierte Browser-Kompatibilitätsdaten; von KIKokon unverändert bezogen. | [caniuse-lite](https://github.com/browserslist/caniuse-lite), [Can I use](https://github.com/Fyrd/caniuse), [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) |
| certifi 2026.11.20 | Verwenden (MPL-2.0). Das CA-Bundle beruht auf Mozillas NSS-Root-Zertifikaten; die MPL-Hinweise und der Quellbezug bleiben erhalten. Bei Weitergabe des Wheels dessen Lizenzdatei mitliefern und den entsprechenden Quellcode zugänglich machen. | [PyPI](https://pypi.org/project/certifi/2026.11.20/), [LICENSE](https://github.com/certifi/python-certifi/blob/master/LICENSE) |
| paho-mqtt 2.2.0 | Verwenden unter BSD-3-Clause (Eclipse Distribution License 1.0; angebotene Alternative EPL-2.0). Copyright (c) Eclipse Foundation und Mitwirkende. Lizenzhinweise des Wheels bei Weitergabe erhalten. | [PyPI-Paket 2.2.0](https://pypi.org/project/paho-mqtt/2.2.0/), [Lizenz](https://github.com/eclipse-paho/paho.mqtt.python/blob/master/LICENSE.txt) |
| pywebpush 2.5.0, py-vapid 1.9.6 | Verwenden (MPL-2.0) für den Web-Push-Kanal der Benachrichtigungen (TW-417). Copyright (c) Mozilla Foundation und Mitwirkende. Unverändert als Wheel bezogen; bei Weitergabe die Lizenzdateien der Wheels mitliefern und den entsprechenden Quellcode zugänglich machen. | [pywebpush 2.5.0](https://pypi.org/project/pywebpush/2.5.0/), [py-vapid 1.9.6](https://pypi.org/project/py-vapid/1.9.6/), [Quellcode](https://github.com/web-push-libs/pywebpush) |
| cffi 2.1.1 | Verwenden (MIT-0, MIT ohne Namensnennungspflicht). Abhängigkeit von cryptography, als fertiges Wheel (auch arm64) bezogen. | [PyPI-Paket 2.1.1](https://pypi.org/project/cffi/2.1.1/), [Quellcode](https://github.com/python-cffi/cffi) |
| Watchtower (`nickfedor/watchtower:1.25.1`) | Verwenden als separat bezogenes Container-Image, aus dem Quellcodeexport ausschließen. Der referenzierte Fork von Nicholas Fedor steht unter Apache-2.0; Release v1.25.1 ist in beiden Compose-Dateien mit dem Multi-Arch-Digest fixiert. Bei einem Image-Export muss dessen Digest/Revision und die zugehörige Lizenz geprüft werden. | [Watchtower-Fork und Lizenz](https://github.com/nicholas-fedor/watchtower), [Release v1.25.1](https://github.com/nicholas-fedor/watchtower/releases/tag/v1.25.1), [Image](https://hub.docker.com/r/nickfedor/watchtower) |
| Oracle JDBC `ojdbc11` 23.26.4.0.0 | Ausschließen (Oracle Free Use Terms and Conditions, FUTC). Oracle America, Inc. Die Jakarta-Vorlage referenziert den Maven-Download und prüft beim lokalen Container-Build dessen SHA-256. | [Maven-Artefakt](https://central.sonatype.com/artifact/com.oracle.database.jdbc/ojdbc11/23.26.4.0.0), [Oracle-Lizenz](https://www.oracle.com/downloads/licenses/oracle-free-license.html), [Oracle Maven Guide](https://www.oracle.com/database/technologies/maven-central-guide.html) |

Die Paketquellen und mitgelieferten `LICENSE`-/`NOTICE`-Dateien enthalten die vollständigen Lizenz- und Copyright-Hinweise. Bei Weitergabe gebauter Images sind die Hinweise und bei Copyleft-Lizenzen die Quellcodepflichten der jeweiligen Komponenten zu beachten. Der Quellcodeexport enthält die Lockfiles, Vorlagen und dieses Verzeichnis. Gradle Wrapper 9.9.4 (Apache-2.0) ist Bestandteil der Jakarta-Vorlage ([Gradle](https://github.com/gradle/gradle/tree/v9.9.4)). Die Abhängigkeiten eines daraus neu gebauten Jakarta-Projekts werden durch dessen Betreiber erfasst.

## Schriftlizenzen

Die folgenden Schriften stammen aus `@excalidraw/excalidraw` 0.18.1 (Vite kopiert alle neun Familien aus `dist/prod/fonts`), KaTeX 0.18.10 und PrimeIcons 7.0.0. Versionen und Copyright-Vermerke wurden aus den Name-Tabellen der ausgelieferten WOFF2-Dateien gelesen. Diese Hinweise werden auch als statische Datei `/third-party-font-licenses.md` im Frontend ausgeliefert.

| Schrift | Version | Lizenz | Quelle / Copyright |
|---|---|---|---|
| DM Sans (Variable) | Brandkit 1.0 | OFL-1.1 | [DM Sans Project Authors](https://github.com/google/fonts/tree/main/ofl/dmsans), vollständiger Lizenztext in brand/OFL.txt |
| Assistant | 3.000 | OFL-1.1 | [The Assistant Project Authors (2020); The Source Sans Pro Authors (2010), Reserved Font Name Source](https://github.com/hafontia/Assistant) |
| Cascadia | 2005.150 | OFL-basierte Lizenz (siehe unten) | [© 2020 Microsoft Corporation](https://github.com/microsoft/cascadia-code) |
| ComicShanns | 1.3.0 | MIT | [Shannon Miwa (2018), Jesus Gonzalez (2023), Rodrigo Batista de Moraes (2023), Fini Jastrow (2024), Kyle Beechly (2024)](https://github.com/excalidraw/excalidraw/tree/v0.18.1/packages/excalidraw/fonts/ComicShanns) |
| Excalifont | 1.000 | OFL-1.1 | [Copyright (c) 2024 by Excalidraw](https://github.com/excalidraw/excalidraw/tree/v0.18.1/packages/excalidraw/fonts/Excalifont) |
| Liberation Sans | 1.05 | GPL-2.0-only mit Liberation-Font-Ausnahmen | [Digitized data © 2007 Ascender Corporation; Red Hat](https://github.com/liberationfonts/liberation-1.7-fonts) |
| Lilita One | 1.002 | OFL-1.1 | [Copyright (c) 2011 Juan Montoreano, Reserved Font Name Lilita One](https://github.com/google/fonts/tree/main/ofl/lilitaone) |
| Nunito | 3.602 | OFL-1.1 | [Copyright 2014 The Nunito Project Authors](https://github.com/googlefonts/nunito) |
| Virgil | 001.001 | OFL-1.1 | [Copyright (c) 2011 by Your Own Font Foundry](https://github.com/excalidraw/virgil) |
| Xiaolai | 3.11 | OFL-1.1 | [Copyright © 2020 LXGW](https://github.com/lxgw/kose-font) |
| KaTeX (Mathematikschriften) | 1.1 (Paket 0.18.10) | OFL-1.1 | [Copyright (c) 2009–2010 Design Science, Inc.; 2014–2018 Khan Academy. Reserved Font Names KaTeX_AMS, KaTeX_Caligraphic, KaTeX_Fraktur, KaTeX_Main, KaTeX_Math, KaTeX_SansSerif, KaTeX_Script, KaTeX_Size1–4, KaTeX_Typewriter](https://github.com/KaTeX/KaTeX) |
| PrimeIcons | 1.0 (Paket 7.0.0) | MIT | [PrimeTek Informatics; Copyright (c) 2018–2021 PrimeTek](https://github.com/primefaces/primeicons) |

Liberation Sans 1.05 enthält im Gegensatz zu den Versionen ab 2.00 keine OFL-Lizenz. Es gelten die [Liberation Font License](https://fedoraproject.org/wiki/Licensing/LiberationFontLicense) und GPL v2. Der historische [Upstream](https://github.com/liberationfonts/liberation-1.7-fonts) dokumentiert die Lizenz der 1.x-Reihe. Bei Weitergabe der Schriftdatei den entsprechenden Schriftquellcode der Version 1.05 verfügbar machen. KIKokon verteilt die Schriftdateien unverändert aus Excalidraw; die Lizenz- und Quellcodehinweise sind bei Weitergabe zu erhalten.

### SIL Open Font License 1.1

Die Copyright-Vermerke der einzelnen OFL-Schriften stehen oben.

```text
This Font Software is licensed under the SIL Open Font License, Version 1.1.
This license is copied below, and is also available with a FAQ at:
https://openfontlicense.org


-----------------------------------------------------------
SIL OPEN FONT LICENSE Version 1.1 - 26 February 2007
-----------------------------------------------------------

PREAMBLE
The goals of the Open Font License (OFL) are to stimulate worldwide
development of collaborative font projects, to support the font creation
efforts of academic and linguistic communities, and to provide a free and
open framework in which fonts may be shared and improved in partnership
with others.

The OFL allows the licensed fonts to be used, studied, modified and
redistributed freely as long as they are not sold by themselves. The
fonts, including any derivative works, can be bundled, embedded,
redistributed and/or sold with any software provided that any reserved
names are not used by derivative works. The fonts and derivatives,
however, cannot be released under any other type of license. The
requirement for fonts to remain under this license does not apply
to any document created using the fonts or their derivatives.

DEFINITIONS
"Font Software" refers to the set of files released by the Copyright
Holder(s) under this license and clearly marked as such. This may
include source files, build scripts and documentation.

"Reserved Font Name" refers to any names specified as such after the
copyright statement(s).

"Original Version" refers to the collection of Font Software components as
distributed by the Copyright Holder(s).

"Modified Version" refers to any derivative made by adding to, deleting,
or substituting -- in part or in whole -- any of the components of the
Original Version, by changing formats or by porting the Font Software to a
new environment.

"Author" refers to any designer, engineer, programmer, technical
writer or other person who contributed to the Font Software.

PERMISSION & CONDITIONS
Permission is hereby granted, free of charge, to any person obtaining
a copy of the Font Software, to use, study, copy, merge, embed, modify,
redistribute, and sell modified and unmodified copies of the Font
Software, subject to the following conditions:

1) Neither the Font Software nor any of its individual components,
in Original or Modified Versions, may be sold by itself.

2) Original or Modified Versions of the Font Software may be bundled,
redistributed and/or sold with any software, provided that each copy
contains the above copyright notice and this license. These can be
included either as stand-alone text files, human-readable headers or
in the appropriate machine-readable metadata fields within text or
binary files as long as those fields can be easily viewed by the user.

3) No Modified Version of the Font Software may use the Reserved Font
Name(s) unless explicit written permission is granted by the corresponding
Copyright Holder. This restriction only applies to the primary font name as
presented to the users.

4) The name(s) of the Copyright Holder(s) or the Author(s) of the Font
Software shall not be used to promote, endorse or advertise any
Modified Version, except to acknowledge the contribution(s) of the
Copyright Holder(s) and the Author(s) or with their explicit written
permission.

5) The Font Software, modified or unmodified, in part or in whole,
must be distributed entirely under this license, and must not be
distributed under any other license. The requirement for fonts to
remain under this license does not apply to any document created
using the Font Software.

TERMINATION
This license becomes null and void if any of the above conditions are
not met.

DISCLAIMER
THE FONT SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO ANY WARRANTIES OF
MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT
OF COPYRIGHT, PATENT, TRADEMARK, OR OTHER RIGHT. IN NO EVENT SHALL THE
COPYRIGHT HOLDER BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY,
INCLUDING ANY GENERAL, SPECIAL, INDIRECT, INCIDENTAL, OR CONSEQUENTIAL
DAMAGES, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING
FROM, OUT OF THE USE OR INABILITY TO USE THE FONT SOFTWARE OR FROM
OTHER DEALINGS IN THE FONT SOFTWARE.
```

### ComicShanns (MIT)

```text
MIT License

Copyright (c) 2018 Shannon Miwa
Copyright (c) 2023 Jesus Gonzalez
Copyright (c) 2023 Rodrigo Batista de Moraes
Copyright (c) 2024 Fini Jastrow
Copyright (c) 2024 Kyle Beechly

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

### Cascadia (Lizenz aus der ausgelieferten Schriftdatei)

```text
© 2020 Microsoft Corporation. All Rights Reserved.

Microsoft supplied font. You may use this font to create, display, and print content as permitted by the license terms or terms of use, of the Microsoft product, service, or content in which this font was included. You may only (i) embed this font in content as permitted by the embedding restrictions included in this font; and (ii) temporarily download this font to a printer or other output device to help print content. Any other use is prohibited.
 
The following license, based on the SIL Open Font license (https://scripts.sil.org/OFL), applies to this font. Additional license terms may be found on the GitHub repository for this font (https://github.com/microsoft/cascadia-code/blob/master/LICENSE).
 
Permission is hereby granted, free of charge, to any person obtaining a copy of the Font Software, to use, study, copy, merge, embed, modify, redistribute, and sell modified and unmodified copies of the Font Software, subject to the following conditions:
 
1) Neither the Font Software nor any of its individual components, in Original or Modified Versions, may be sold by itself.
 
2) Original or Modified Versions of the Font Software may be bundled, redistributed and/or sold with any software, provided that each copy contains the above copyright notice and this license. These can be included either as stand-alone text files, human-readable headers or in the appropriate machine-readable metadata fields within text or binary files as long as those fields can be easily viewed by the user.
 
3) No Modified Version of the Font Software may use the Reserved Font Name(s) unless explicit written permission is granted by the corresponding Copyright Holder. This restriction only applies to the primary font name as presented to the users.
 
4) The name(s) of the Copyright Holder(s) or the Author(s) of the Font Software shall not be used to promote, endorse or advertise any Modified Version, except to acknowledge the contribution(s) of the Copyright Holder(s) and the Author(s) or with their explicit written permission.
 
5) The Font Software, modified or unmodified, in part or in whole, must be distributed entirely under this license, and must not be distributed under any other license. The requirement for fonts to remain under this license does not apply to any document created using the Font Software.
 
THE FONT SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO ANY WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT OF COPYRIGHT, PATENT, TRADEMARK, OR OTHER RIGHT. IN NO EVENT SHALL THE COPYRIGHT HOLDER BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, INCLUDING ANY GENERAL, SPECIAL, INDIRECT, INCIDENTAL, OR CONSEQUENTIAL DAMAGES, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF THE USE OR INABILITY TO USE THE FONT SOFTWARE OR FROM OTHER DEALINGS IN THE FONT SOFTWARE.
```

### PrimeIcons (MIT)

```text
MIT License

Copyright (c) 2018-2021 PrimeTek

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

### Liberation Sans (GPL-2.0)

Für diese Schrift gelten zusätzlich die [Liberation-Font-Ausnahmen des Rechteinhabers](https://fedoraproject.org/wiki/Licensing/LiberationFontLicense). Sie erlauben die Einbettung in Dokumente und verlangen bei der Verteilung in physischen Produkten die Möglichkeit, den Schriftquellcode zu bearbeiten und die geänderte Schrift wieder zu installieren.

```text
GNU GENERAL PUBLIC LICENSE
                       Version 2, June 1991

 Copyright (C) 1989, 1991 Free Software Foundation, Inc.,
 <https://fsf.org/>
 Everyone is permitted to copy and distribute verbatim copies
 of this license document, but changing it is not allowed.

                            Preamble

  The licenses for most software are designed to take away your
freedom to share and change it.  By contrast, the GNU General Public
License is intended to guarantee your freedom to share and change free
software--to make sure the software is free for all its users.  This
General Public License applies to most of the Free Software
Foundation's software and to any other program whose authors commit to
using it.  (Some other Free Software Foundation software is covered by
the GNU Lesser General Public License instead.)  You can apply it to
your programs, too.

  When we speak of free software, we are referring to freedom, not
price.  Our General Public Licenses are designed to make sure that you
have the freedom to distribute copies of free software (and charge for
this service if you wish), that you receive source code or can get it
if you want it, that you can change the software or use pieces of it
in new free programs; and that you know you can do these things.

  To protect your rights, we need to make restrictions that forbid
anyone to deny you these rights or to ask you to surrender the rights.
These restrictions translate to certain responsibilities for you if you
distribute copies of the software, or if you modify it.

  For example, if you distribute copies of such a program, whether
gratis or for a fee, you must give the recipients all the rights that
you have.  You must make sure that they, too, receive or can get the
source code.  And you must show them these terms so they know their
rights.

  We protect your rights with two steps: (1) copyright the software, and
(2) offer you this license which gives you legal permission to copy,
distribute and/or modify the software.

  Also, for each author's protection and ours, we want to make certain
that everyone understands that there is no warranty for this free
software.  If the software is modified by someone else and passed on, we
want its recipients to know that what they have is not the original, so
that any problems introduced by others will not reflect on the original
authors' reputations.

  Finally, any free program is threatened constantly by software
patents.  We wish to avoid the danger that redistributors of a free
program will individually obtain patent licenses, in effect making the
program proprietary.  To prevent this, we have made it clear that any
patent must be licensed for everyone's free use or not licensed at all.

  The precise terms and conditions for copying, distribution and
modification follow.

                    GNU GENERAL PUBLIC LICENSE
   TERMS AND CONDITIONS FOR COPYING, DISTRIBUTION AND MODIFICATION

  0. This License applies to any program or other work which contains
a notice placed by the copyright holder saying it may be distributed
under the terms of this General Public License.  The "Program", below,
refers to any such program or work, and a "work based on the Program"
means either the Program or any derivative work under copyright law:
that is to say, a work containing the Program or a portion of it,
either verbatim or with modifications and/or translated into another
language.  (Hereinafter, translation is included without limitation in
the term "modification".)  Each licensee is addressed as "you".

Activities other than copying, distribution and modification are not
covered by this License; they are outside its scope.  The act of
running the Program is not restricted, and the output from the Program
is covered only if its contents constitute a work based on the
Program (independent of having been made by running the Program).
Whether that is true depends on what the Program does.

  1. You may copy and distribute verbatim copies of the Program's
source code as you receive it, in any medium, provided that you
conspicuously and appropriately publish on each copy an appropriate
copyright notice and disclaimer of warranty; keep intact all the
notices that refer to this License and to the absence of any warranty;
and give any other recipients of the Program a copy of this License
along with the Program.

You may charge a fee for the physical act of transferring a copy, and
you may at your option offer warranty protection in exchange for a fee.

  2. You may modify your copy or copies of the Program or any portion
of it, thus forming a work based on the Program, and copy and
distribute such modifications or work under the terms of Section 1
above, provided that you also meet all of these conditions:

    a) You must cause the modified files to carry prominent notices
    stating that you changed the files and the date of any change.

    b) You must cause any work that you distribute or publish, that in
    whole or in part contains or is derived from the Program or any
    part thereof, to be licensed as a whole at no charge to all third
    parties under the terms of this License.

    c) If the modified program normally reads commands interactively
    when run, you must cause it, when started running for such
    interactive use in the most ordinary way, to print or display an
    announcement including an appropriate copyright notice and a
    notice that there is no warranty (or else, saying that you provide
    a warranty) and that users may redistribute the program under
    these conditions, and telling the user how to view a copy of this
    License.  (Exception: if the Program itself is interactive but
    does not normally print such an announcement, your work based on
    the Program is not required to print an announcement.)

These requirements apply to the modified work as a whole.  If
identifiable sections of that work are not derived from the Program,
and can be reasonably considered independent and separate works in
themselves, then this License, and its terms, do not apply to those
sections when you distribute them as separate works.  But when you
distribute the same sections as part of a whole which is a work based
on the Program, the distribution of the whole must be on the terms of
this License, whose permissions for other licensees extend to the
entire whole, and thus to each and every part regardless of who wrote it.

Thus, it is not the intent of this section to claim rights or contest
your rights to work written entirely by you; rather, the intent is to
exercise the right to control the distribution of derivative or
collective works based on the Program.

In addition, mere aggregation of another work not based on the Program
with the Program (or with a work based on the Program) on a volume of
a storage or distribution medium does not bring the other work under
the scope of this License.

  3. You may copy and distribute the Program (or a work based on it,
under Section 2) in object code or executable form under the terms of
Sections 1 and 2 above provided that you also do one of the following:

    a) Accompany it with the complete corresponding machine-readable
    source code, which must be distributed under the terms of Sections
    1 and 2 above on a medium customarily used for software interchange; or,

    b) Accompany it with a written offer, valid for at least three
    years, to give any third party, for a charge no more than your
    cost of physically performing source distribution, a complete
    machine-readable copy of the corresponding source code, to be
    distributed under the terms of Sections 1 and 2 above on a medium
    customarily used for software interchange; or,

    c) Accompany it with the information you received as to the offer
    to distribute corresponding source code.  (This alternative is
    allowed only for noncommercial distribution and only if you
    received the program in object code or executable form with such
    an offer, in accord with Subsection b above.)

The source code for a work means the preferred form of the work for
making modifications to it.  For an executable work, complete source
code means all the source code for all modules it contains, plus any
associated interface definition files, plus the scripts used to
control compilation and installation of the executable.  However, as a
special exception, the source code distributed need not include
anything that is normally distributed (in either source or binary
form) with the major components (compiler, kernel, and so on) of the
operating system on which the executable runs, unless that component
itself accompanies the executable.

If distribution of executable or object code is made by offering
access to copy from a designated place, then offering equivalent
access to copy the source code from the same place counts as
distribution of the source code, even though third parties are not
compelled to copy the source along with the object code.

  4. You may not copy, modify, sublicense, or distribute the Program
except as expressly provided under this License.  Any attempt
otherwise to copy, modify, sublicense or distribute the Program is
void, and will automatically terminate your rights under this License.
However, parties who have received copies, or rights, from you under
this License will not have their licenses terminated so long as such
parties remain in full compliance.

  5. You are not required to accept this License, since you have not
signed it.  However, nothing else grants you permission to modify or
distribute the Program or its derivative works.  These actions are
prohibited by law if you do not accept this License.  Therefore, by
modifying or distributing the Program (or any work based on the
Program), you indicate your acceptance of this License to do so, and
all its terms and conditions for copying, distributing or modifying
the Program or works based on it.

  6. Each time you redistribute the Program (or any work based on the
Program), the recipient automatically receives a license from the
original licensor to copy, distribute or modify the Program subject to
these terms and conditions.  You may not impose any further
restrictions on the recipients' exercise of the rights granted herein.
You are not responsible for enforcing compliance by third parties to
this License.

  7. If, as a consequence of a court judgment or allegation of patent
infringement or for any other reason (not limited to patent issues),
conditions are imposed on you (whether by court order, agreement or
otherwise) that contradict the conditions of this License, they do not
excuse you from the conditions of this License.  If you cannot
distribute so as to satisfy simultaneously your obligations under this
License and any other pertinent obligations, then as a consequence you
may not distribute the Program at all.  For example, if a patent
license would not permit royalty-free redistribution of the Program by
all those who receive copies directly or indirectly through you, then
the only way you could satisfy both it and this License would be to
refrain entirely from distribution of the Program.

If any portion of this section is held invalid or unenforceable under
any particular circumstance, the balance of the section is intended to
apply and the section as a whole is intended to apply in other
circumstances.

It is not the purpose of this section to induce you to infringe any
patents or other property right claims or to contest validity of any
such claims; this section has the sole purpose of protecting the
integrity of the free software distribution system, which is
implemented by public license practices.  Many people have made
generous contributions to the wide range of software distributed
through that system in reliance on consistent application of that
system; it is up to the author/donor to decide if he or she is willing
to distribute software through any other system and a licensee cannot
impose that choice.

This section is intended to make thoroughly clear what is believed to
be a consequence of the rest of this License.

  8. If the distribution and/or use of the Program is restricted in
certain countries either by patents or by copyrighted interfaces, the
original copyright holder who places the Program under this License
may add an explicit geographical distribution limitation excluding
those countries, so that distribution is permitted only in or among
countries not thus excluded.  In such case, this License incorporates
the limitation as if written in the body of this License.

  9. The Free Software Foundation may publish revised and/or new versions
of the General Public License from time to time.  Such new versions will
be similar in spirit to the present version, but may differ in detail to
address new problems or concerns.

Each version is given a distinguishing version number.  If the Program
specifies a version number of this License which applies to it and "any
later version", you have the option of following the terms and conditions
either of that version or of any later version published by the Free
Software Foundation.  If the Program does not specify a version number of
this License, you may choose any version ever published by the Free Software
Foundation.

  10. If you wish to incorporate parts of the Program into other free
programs whose distribution conditions are different, write to the author
to ask for permission.  For software which is copyrighted by the Free
Software Foundation, write to the Free Software Foundation; we sometimes
make exceptions for this.  Our decision will be guided by the two goals
of preserving the free status of all derivatives of our free software and
of promoting the sharing and reuse of software generally.

                            NO WARRANTY

  11. BECAUSE THE PROGRAM IS LICENSED FREE OF CHARGE, THERE IS NO WARRANTY
FOR THE PROGRAM, TO THE EXTENT PERMITTED BY APPLICABLE LAW.  EXCEPT WHEN
OTHERWISE STATED IN WRITING THE COPYRIGHT HOLDERS AND/OR OTHER PARTIES
PROVIDE THE PROGRAM "AS IS" WITHOUT WARRANTY OF ANY KIND, EITHER EXPRESSED
OR IMPLIED, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES OF
MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE.  THE ENTIRE RISK AS
TO THE QUALITY AND PERFORMANCE OF THE PROGRAM IS WITH YOU.  SHOULD THE
PROGRAM PROVE DEFECTIVE, YOU ASSUME THE COST OF ALL NECESSARY SERVICING,
REPAIR OR CORRECTION.

  12. IN NO EVENT UNLESS REQUIRED BY APPLICABLE LAW OR AGREED TO IN WRITING
WILL ANY COPYRIGHT HOLDER, OR ANY OTHER PARTY WHO MAY MODIFY AND/OR
REDISTRIBUTE THE PROGRAM AS PERMITTED ABOVE, BE LIABLE TO YOU FOR DAMAGES,
INCLUDING ANY GENERAL, SPECIAL, INCIDENTAL OR CONSEQUENTIAL DAMAGES ARISING
OUT OF THE USE OR INABILITY TO USE THE PROGRAM (INCLUDING BUT NOT LIMITED
TO LOSS OF DATA OR DATA BEING RENDERED INACCURATE OR LOSSES SUSTAINED BY
YOU OR THIRD PARTIES OR A FAILURE OF THE PROGRAM TO OPERATE WITH ANY OTHER
PROGRAMS), EVEN IF SUCH HOLDER OR OTHER PARTY HAS BEEN ADVISED OF THE
POSSIBILITY OF SUCH DAMAGES.

                     END OF TERMS AND CONDITIONS

            How to Apply These Terms to Your New Programs

  If you develop a new program, and you want it to be of the greatest
possible use to the public, the best way to achieve this is to make it
free software which everyone can redistribute and change under these terms.

  To do so, attach the following notices to the program.  It is safest
to attach them to the start of each source file to most effectively
convey the exclusion of warranty; and each file should have at least
the "copyright" line and a pointer to where the full notice is found.

    <one line to give the program's name and a brief idea of what it does.>
    Copyright (C) <year>  <name of author>

    This program is free software; you can redistribute it and/or modify
    it under the terms of the GNU General Public License as published by
    the Free Software Foundation; either version 2 of the License, or
    (at your option) any later version.

    This program is distributed in the hope that it will be useful,
    but WITHOUT ANY WARRANTY; without even the implied warranty of
    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
    GNU General Public License for more details.

    You should have received a copy of the GNU General Public License along
    with this program; if not, see <https://www.gnu.org/licenses/>.

Also add information on how to contact you by electronic and paper mail.

If the program is interactive, make it output a short notice like this
when it starts in an interactive mode:

    Gnomovision version 69, Copyright (C) year name of author
    Gnomovision comes with ABSOLUTELY NO WARRANTY; for details type `show w'.
    This is free software, and you are welcome to redistribute it
    under certain conditions; type `show c' for details.

The hypothetical commands `show w' and `show c' should show the appropriate
parts of the General Public License.  Of course, the commands you use may
be called something other than `show w' and `show c'; they could even be
mouse-clicks or menu items--whatever suits your program.

You should also get your employer (if you work as a programmer) or your
school, if any, to sign a "copyright disclaimer" for the program, if
necessary.  Here is a sample; alter the names:

  Yoyodyne, Inc., hereby disclaims all copyright interest in the program
  `Gnomovision' (which makes passes at compilers) written by James Hacker.

  <signature of Moe Ghoul>, 1 April 1989
  Moe Ghoul, President of Vice

This General Public License does not permit incorporating your program into
proprietary programs.  If your program is a subroutine library, you may
consider it more useful to permit linking proprietary applications with the
library.  If this is what you want to do, use the GNU Lesser General
Public License instead of this License.
```

## Backend (PyPI)

| Paket | Version | Lizenz | Quelle |
|---|---|---|---|
| aiohappyeyeballs | 2.7.1 | PSF-2.0 | [Paketquelle](https://pypi.org/project/aiohappyeyeballs/2.7.1/) |
| aiohttp | 3.14.5 | Apache-2.0 AND MIT | [Paketquelle](https://pypi.org/project/aiohttp/3.14.5/) |
| aiosignal | 1.4.0 | Apache-2.0 | [Paketquelle](https://pypi.org/project/aiosignal/1.4.0/) |
| annotated-types | 0.8.0 | MIT | [Paketquelle](https://pypi.org/project/annotated-types/0.8.0/) |
| anyio | 4.16.0 | MIT | [Paketquelle](https://pypi.org/project/anyio/4.16.0/) |
| asgiref | 3.14.0 | BSD-3-Clause | [Paketquelle](https://pypi.org/project/asgiref/3.14.0/) |
| attrs | 26.1.0 | MIT | [Paketquelle](https://pypi.org/project/attrs/26.1.0/) |
| certifi | 2026.11.20 | MPL-2.0 | [Paketquelle](https://pypi.org/project/certifi/2026.11.20/) |
| cffi | 2.1.1 | MIT-0 | [Paketquelle](https://pypi.org/project/cffi/2.1.1/) |
| charset-normalizer | 3.5.3 | MIT | [Paketquelle](https://pypi.org/project/charset-normalizer/3.5.3/) |
| coverage | 7.18.0 | Apache-2.0 | [Paketquelle](https://pypi.org/project/coverage/7.18.0/) |
| cryptography | 51.0.1 | Apache-2.0 OR BSD-3-Clause | [Paketquelle](https://pypi.org/project/cryptography/51.0.1/) |
| django | 5.2.20 | BSD-3-Clause | [Paketquelle](https://pypi.org/project/django/5.2.20/) |
| django-cors-headers | 4.9.0 | MIT | [Paketquelle](https://pypi.org/project/django-cors-headers/4.9.0/) |
| django-ninja | 1.8.0 | MIT | [Paketquelle](https://pypi.org/project/django-ninja/1.8.0/) |
| frozenlist | 1.8.0 | Apache-2.0 | [Paketquelle](https://pypi.org/project/frozenlist/1.8.0/) |
| gunicorn | 27.0.1 | MIT | [Paketquelle](https://pypi.org/project/gunicorn/27.0.1/) |
| h11 | 0.16.0 | MIT | [Paketquelle](https://pypi.org/project/h11/0.16.0/) |
| http-ece | 1.2.3 | MIT | [Paketquelle](https://pypi.org/project/http-ece/1.2.3/) |
| httpcore | 1.0.9 | BSD-3-Clause | [Paketquelle](https://pypi.org/project/httpcore/1.0.9/) |
| httpx | 0.29.0 | BSD-3-Clause | [Paketquelle](https://pypi.org/project/httpx/0.29.0/) |
| idna | 3.22 | BSD-3-Clause | [Paketquelle](https://pypi.org/project/idna/3.22/) |
| multidict | 7.3.0 | Apache-2.0 | [Paketquelle](https://pypi.org/project/multidict/7.3.0/) |
| paho-mqtt | 2.2.0 | EPL-2.0 OR BSD-3-Clause | [Paketquelle](https://pypi.org/project/paho-mqtt/2.2.0/) |
| pillow | 13.0.0 | MIT-CMU | [Paketquelle](https://pypi.org/project/pillow/13.0.0/) |
| propcache | 0.5.4 | Apache-2.0 | [Paketquelle](https://pypi.org/project/propcache/0.5.4/) |
| psycopg | 3.3.10 | LGPL-3.0-only | [Paketquelle](https://pypi.org/project/psycopg/3.3.10/) |
| psycopg-binary | 3.3.10 | LGPL-3.0-only | [Paketquelle](https://pypi.org/project/psycopg-binary/3.3.10/) |
| py-vapid | 1.9.6 | MPL-2.0 | [Paketquelle](https://pypi.org/project/py-vapid/1.9.6/) |
| pycparser | 3.12 | BSD-3-Clause | [Paketquelle](https://pypi.org/project/pycparser/3.12/) |
| pydantic | 2.14.4 | MIT | [Paketquelle](https://pypi.org/project/pydantic/2.14.4/) |
| pydantic-core | 2.50.5 | MIT | [Paketquelle](https://pypi.org/project/pydantic-core/2.50.5/) |
| pypdf | 7.4.2 | BSD-3-Clause | [Paketquelle](https://pypi.org/project/pypdf/7.4.2/) |
| pywebpush | 2.5.0 | MPL-2.0 | [Paketquelle](https://pypi.org/project/pywebpush/2.5.0/) |
| pyyaml | 6.0.5 | MIT | [Paketquelle](https://pypi.org/project/pyyaml/6.0.5/) |
| requests | 2.34.2 | Apache-2.0 | [Paketquelle](https://pypi.org/project/requests/2.34.2/) |
| sqlparse | 0.6.1 | BSD-3-Clause | [Paketquelle](https://pypi.org/project/sqlparse/0.6.1/) |
| tblib | 3.2.2 | BSD-2-Clause | [Paketquelle](https://pypi.org/project/tblib/3.2.2/) |
| typing-extensions | 4.16.0 | PSF-2.0 | [Paketquelle](https://pypi.org/project/typing-extensions/4.16.0/) |
| typing-inspection | 0.4.5 | MIT | [Paketquelle](https://pypi.org/project/typing-inspection/0.4.5/) |
| tzdata | 2026.6 | Apache-2.0 | [Paketquelle](https://pypi.org/project/tzdata/2026.6/) |
| urllib3 | 2.8.1 | MIT | [Paketquelle](https://pypi.org/project/urllib3/2.8.1/) |
| yarl | 1.25.1 | Apache-2.0 | [Paketquelle](https://pypi.org/project/yarl/1.25.1/) |

## Frontend (npm)

| Paket | Version | Lizenz | Quelle |
|---|---|---|---|
| @adobe/css-tools | 4.5.0 | MIT | [Paketquelle](https://www.npmjs.com/package/@adobe/css-tools/v/4.5.0) |
| @antfu/install-pkg | 2.1.0 | MIT | [Paketquelle](https://www.npmjs.com/package/@antfu/install-pkg/v/2.1.0) |
| @babel/code-frame | 7.29.7 | MIT | [Paketquelle](https://www.npmjs.com/package/@babel/code-frame/v/7.29.7) |
| @babel/compat-data | 7.29.7 | MIT | [Paketquelle](https://www.npmjs.com/package/@babel/compat-data/v/7.29.7) |
| @babel/core | 7.29.13 | MIT | [Paketquelle](https://www.npmjs.com/package/@babel/core/v/7.29.13) |
| @babel/generator | 7.29.14 | MIT | [Paketquelle](https://www.npmjs.com/package/@babel/generator/v/7.29.14) |
| @babel/helper-compilation-targets | 7.29.13 | MIT | [Paketquelle](https://www.npmjs.com/package/@babel/helper-compilation-targets/v/7.29.13) |
| @babel/helper-globals | 7.29.7 | MIT | [Paketquelle](https://www.npmjs.com/package/@babel/helper-globals/v/7.29.7) |
| @babel/helper-module-imports | 7.29.7 | MIT | [Paketquelle](https://www.npmjs.com/package/@babel/helper-module-imports/v/7.29.7) |
| @babel/helper-module-transforms | 7.29.14 | MIT | [Paketquelle](https://www.npmjs.com/package/@babel/helper-module-transforms/v/7.29.14) |
| @babel/helper-plugin-utils | 7.29.7 | MIT | [Paketquelle](https://www.npmjs.com/package/@babel/helper-plugin-utils/v/7.29.7) |
| @babel/helper-string-parser | 7.29.14 | MIT | [Paketquelle](https://www.npmjs.com/package/@babel/helper-string-parser/v/7.29.14) |
| @babel/helper-validator-identifier | 7.29.7 | MIT | [Paketquelle](https://www.npmjs.com/package/@babel/helper-validator-identifier/v/7.29.7) |
| @babel/helper-validator-option | 7.29.7 | MIT | [Paketquelle](https://www.npmjs.com/package/@babel/helper-validator-option/v/7.29.7) |
| @babel/helpers | 7.29.14 | MIT | [Paketquelle](https://www.npmjs.com/package/@babel/helpers/v/7.29.14) |
| @babel/parser | 7.29.14 | MIT | [Paketquelle](https://www.npmjs.com/package/@babel/parser/v/7.29.14) |
| @babel/plugin-transform-react-jsx-self | 7.29.7 | MIT | [Paketquelle](https://www.npmjs.com/package/@babel/plugin-transform-react-jsx-self/v/7.29.7) |
| @babel/plugin-transform-react-jsx-source | 7.29.7 | MIT | [Paketquelle](https://www.npmjs.com/package/@babel/plugin-transform-react-jsx-source/v/7.29.7) |
| @babel/runtime | 7.29.14 | MIT | [Paketquelle](https://www.npmjs.com/package/@babel/runtime/v/7.29.14) |
| @babel/template | 7.29.7 | MIT | [Paketquelle](https://www.npmjs.com/package/@babel/template/v/7.29.7) |
| @babel/traverse | 7.29.14 | MIT | [Paketquelle](https://www.npmjs.com/package/@babel/traverse/v/7.29.14) |
| @babel/types | 7.29.14 | MIT | [Paketquelle](https://www.npmjs.com/package/@babel/types/v/7.29.14) |
| @bcoe/v8-coverage | 1.0.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@bcoe/v8-coverage/v/1.0.2) |
| @braintree/sanitize-url | 6.0.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@braintree/sanitize-url/v/6.0.2) |
| @braintree/sanitize-url | 7.1.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@braintree/sanitize-url/v/7.1.2) |
| @chevrotain/cst-dts-gen | 11.0.3 | Apache-2.0 | [Paketquelle](https://www.npmjs.com/package/@chevrotain/cst-dts-gen/v/11.0.3) |
| @chevrotain/cst-dts-gen | 13.2.0 | Apache-2.0 | [Paketquelle](https://www.npmjs.com/package/@chevrotain/cst-dts-gen/v/13.2.0) |
| @chevrotain/gast | 11.0.3 | Apache-2.0 | [Paketquelle](https://www.npmjs.com/package/@chevrotain/gast/v/11.0.3) |
| @chevrotain/gast | 13.2.0 | Apache-2.0 | [Paketquelle](https://www.npmjs.com/package/@chevrotain/gast/v/13.2.0) |
| @chevrotain/regexp-to-ast | 11.0.3 | Apache-2.0 | [Paketquelle](https://www.npmjs.com/package/@chevrotain/regexp-to-ast/v/11.0.3) |
| @chevrotain/regexp-to-ast | 13.2.0 | Apache-2.0 | [Paketquelle](https://www.npmjs.com/package/@chevrotain/regexp-to-ast/v/13.2.0) |
| @chevrotain/types | 11.0.3 | Apache-2.0 | [Paketquelle](https://www.npmjs.com/package/@chevrotain/types/v/11.0.3) |
| @chevrotain/types | 11.1.2 | Apache-2.0 | [Paketquelle](https://www.npmjs.com/package/@chevrotain/types/v/11.1.2) |
| @chevrotain/types | 13.2.0 | Apache-2.0 | [Paketquelle](https://www.npmjs.com/package/@chevrotain/types/v/13.2.0) |
| @chevrotain/utils | 11.0.3 | Apache-2.0 | [Paketquelle](https://www.npmjs.com/package/@chevrotain/utils/v/11.0.3) |
| @chevrotain/utils | 13.2.0 | Apache-2.0 | [Paketquelle](https://www.npmjs.com/package/@chevrotain/utils/v/13.2.0) |
| @esbuild/aix-ppc64 | 0.25.12 | MIT | [Paketquelle](https://www.npmjs.com/package/@esbuild/aix-ppc64/v/0.25.12) |
| @esbuild/android-arm | 0.25.12 | MIT | [Paketquelle](https://www.npmjs.com/package/@esbuild/android-arm/v/0.25.12) |
| @esbuild/android-arm64 | 0.25.12 | MIT | [Paketquelle](https://www.npmjs.com/package/@esbuild/android-arm64/v/0.25.12) |
| @esbuild/android-x64 | 0.25.12 | MIT | [Paketquelle](https://www.npmjs.com/package/@esbuild/android-x64/v/0.25.12) |
| @esbuild/darwin-arm64 | 0.25.12 | MIT | [Paketquelle](https://www.npmjs.com/package/@esbuild/darwin-arm64/v/0.25.12) |
| @esbuild/darwin-x64 | 0.25.12 | MIT | [Paketquelle](https://www.npmjs.com/package/@esbuild/darwin-x64/v/0.25.12) |
| @esbuild/freebsd-arm64 | 0.25.12 | MIT | [Paketquelle](https://www.npmjs.com/package/@esbuild/freebsd-arm64/v/0.25.12) |
| @esbuild/freebsd-x64 | 0.25.12 | MIT | [Paketquelle](https://www.npmjs.com/package/@esbuild/freebsd-x64/v/0.25.12) |
| @esbuild/linux-arm | 0.25.12 | MIT | [Paketquelle](https://www.npmjs.com/package/@esbuild/linux-arm/v/0.25.12) |
| @esbuild/linux-arm64 | 0.25.12 | MIT | [Paketquelle](https://www.npmjs.com/package/@esbuild/linux-arm64/v/0.25.12) |
| @esbuild/linux-ia32 | 0.25.12 | MIT | [Paketquelle](https://www.npmjs.com/package/@esbuild/linux-ia32/v/0.25.12) |
| @esbuild/linux-loong64 | 0.25.12 | MIT | [Paketquelle](https://www.npmjs.com/package/@esbuild/linux-loong64/v/0.25.12) |
| @esbuild/linux-mips64el | 0.25.12 | MIT | [Paketquelle](https://www.npmjs.com/package/@esbuild/linux-mips64el/v/0.25.12) |
| @esbuild/linux-ppc64 | 0.25.12 | MIT | [Paketquelle](https://www.npmjs.com/package/@esbuild/linux-ppc64/v/0.25.12) |
| @esbuild/linux-riscv64 | 0.25.12 | MIT | [Paketquelle](https://www.npmjs.com/package/@esbuild/linux-riscv64/v/0.25.12) |
| @esbuild/linux-s390x | 0.25.12 | MIT | [Paketquelle](https://www.npmjs.com/package/@esbuild/linux-s390x/v/0.25.12) |
| @esbuild/linux-x64 | 0.25.12 | MIT | [Paketquelle](https://www.npmjs.com/package/@esbuild/linux-x64/v/0.25.12) |
| @esbuild/netbsd-arm64 | 0.25.12 | MIT | [Paketquelle](https://www.npmjs.com/package/@esbuild/netbsd-arm64/v/0.25.12) |
| @esbuild/netbsd-x64 | 0.25.12 | MIT | [Paketquelle](https://www.npmjs.com/package/@esbuild/netbsd-x64/v/0.25.12) |
| @esbuild/openbsd-arm64 | 0.25.12 | MIT | [Paketquelle](https://www.npmjs.com/package/@esbuild/openbsd-arm64/v/0.25.12) |
| @esbuild/openbsd-x64 | 0.25.12 | MIT | [Paketquelle](https://www.npmjs.com/package/@esbuild/openbsd-x64/v/0.25.12) |
| @esbuild/openharmony-arm64 | 0.25.12 | MIT | [Paketquelle](https://www.npmjs.com/package/@esbuild/openharmony-arm64/v/0.25.12) |
| @esbuild/sunos-x64 | 0.25.12 | MIT | [Paketquelle](https://www.npmjs.com/package/@esbuild/sunos-x64/v/0.25.12) |
| @esbuild/win32-arm64 | 0.25.12 | MIT | [Paketquelle](https://www.npmjs.com/package/@esbuild/win32-arm64/v/0.25.12) |
| @esbuild/win32-ia32 | 0.25.12 | MIT | [Paketquelle](https://www.npmjs.com/package/@esbuild/win32-ia32/v/0.25.12) |
| @esbuild/win32-x64 | 0.25.12 | MIT | [Paketquelle](https://www.npmjs.com/package/@esbuild/win32-x64/v/0.25.12) |
| @excalidraw/excalidraw | 0.18.1 | MIT | [Paketquelle](https://www.npmjs.com/package/@excalidraw/excalidraw/v/0.18.1) |
| @excalidraw/laser-pointer | 1.3.1 | MIT | [Paketquelle](https://www.npmjs.com/package/@excalidraw/laser-pointer/v/1.3.1) |
| @excalidraw/markdown-to-text | 0.1.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@excalidraw/markdown-to-text/v/0.1.2) |
| @excalidraw/mermaid-to-excalidraw | 2.2.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@excalidraw/mermaid-to-excalidraw/v/2.2.2) |
| @excalidraw/random-username | 1.1.0 | MIT | [Paketquelle](https://www.npmjs.com/package/@excalidraw/random-username/v/1.1.0) |
| @exodus/bytes | 1.16.0 | MIT | [Paketquelle](https://www.npmjs.com/package/@exodus/bytes/v/1.16.0) |
| @floating-ui/core | 1.8.0 | MIT | [Paketquelle](https://www.npmjs.com/package/@floating-ui/core/v/1.8.0) |
| @floating-ui/dom | 1.8.0 | MIT | [Paketquelle](https://www.npmjs.com/package/@floating-ui/dom/v/1.8.0) |
| @floating-ui/react-dom | 2.1.9 | MIT | [Paketquelle](https://www.npmjs.com/package/@floating-ui/react-dom/v/2.1.9) |
| @floating-ui/utils | 0.2.12 | MIT | [Paketquelle](https://www.npmjs.com/package/@floating-ui/utils/v/0.2.12) |
| @iconify/types | 2.0.0 | MIT | [Paketquelle](https://www.npmjs.com/package/@iconify/types/v/2.0.0) |
| @iconify/utils | 3.1.8 | MIT | [Paketquelle](https://www.npmjs.com/package/@iconify/utils/v/3.1.8) |
| @jridgewell/gen-mapping | 0.3.13 | MIT | [Paketquelle](https://www.npmjs.com/package/@jridgewell/gen-mapping/v/0.3.13) |
| @jridgewell/remapping | 2.3.5 | MIT | [Paketquelle](https://www.npmjs.com/package/@jridgewell/remapping/v/2.3.5) |
| @jridgewell/resolve-uri | 3.1.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@jridgewell/resolve-uri/v/3.1.2) |
| @jridgewell/sourcemap-codec | 1.6.0 | MIT | [Paketquelle](https://www.npmjs.com/package/@jridgewell/sourcemap-codec/v/1.6.0) |
| @jridgewell/trace-mapping | 0.3.31 | MIT | [Paketquelle](https://www.npmjs.com/package/@jridgewell/trace-mapping/v/0.3.31) |
| @mermaid-js/parser | 0.6.3 | MIT | [Paketquelle](https://www.npmjs.com/package/@mermaid-js/parser/v/0.6.3) |
| @mermaid-js/parser | 1.2.1 | MIT | [Paketquelle](https://www.npmjs.com/package/@mermaid-js/parser/v/1.2.1) |
| @mermaid-js/parser | 2.0.1 | MIT | [Paketquelle](https://www.npmjs.com/package/@mermaid-js/parser/v/2.0.1) |
| @oxlint/darwin-arm64 | 0.15.15 | MIT | [Paketquelle](https://www.npmjs.com/package/@oxlint/darwin-arm64/v/0.15.15) |
| @oxlint/darwin-x64 | 0.15.15 | MIT | [Paketquelle](https://www.npmjs.com/package/@oxlint/darwin-x64/v/0.15.15) |
| @oxlint/linux-arm64-gnu | 0.15.15 | MIT | [Paketquelle](https://www.npmjs.com/package/@oxlint/linux-arm64-gnu/v/0.15.15) |
| @oxlint/linux-arm64-musl | 0.15.15 | MIT | [Paketquelle](https://www.npmjs.com/package/@oxlint/linux-arm64-musl/v/0.15.15) |
| @oxlint/linux-x64-gnu | 0.15.15 | MIT | [Paketquelle](https://www.npmjs.com/package/@oxlint/linux-x64-gnu/v/0.15.15) |
| @oxlint/linux-x64-musl | 0.15.15 | MIT | [Paketquelle](https://www.npmjs.com/package/@oxlint/linux-x64-musl/v/0.15.15) |
| @oxlint/win32-arm64 | 0.15.15 | MIT | [Paketquelle](https://www.npmjs.com/package/@oxlint/win32-arm64/v/0.15.15) |
| @oxlint/win32-x64 | 0.15.15 | MIT | [Paketquelle](https://www.npmjs.com/package/@oxlint/win32-x64/v/0.15.15) |
| @radix-ui/primitive | 1.0.0 | MIT | [Paketquelle](https://www.npmjs.com/package/@radix-ui/primitive/v/1.0.0) |
| @radix-ui/primitive | 1.1.1 | MIT | [Paketquelle](https://www.npmjs.com/package/@radix-ui/primitive/v/1.1.1) |
| @radix-ui/react-arrow | 1.1.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@radix-ui/react-arrow/v/1.1.2) |
| @radix-ui/react-collection | 1.0.1 | MIT | [Paketquelle](https://www.npmjs.com/package/@radix-ui/react-collection/v/1.0.1) |
| @radix-ui/react-compose-refs | 1.0.0 | MIT | [Paketquelle](https://www.npmjs.com/package/@radix-ui/react-compose-refs/v/1.0.0) |
| @radix-ui/react-compose-refs | 1.1.1 | MIT | [Paketquelle](https://www.npmjs.com/package/@radix-ui/react-compose-refs/v/1.1.1) |
| @radix-ui/react-context | 1.0.0 | MIT | [Paketquelle](https://www.npmjs.com/package/@radix-ui/react-context/v/1.0.0) |
| @radix-ui/react-context | 1.1.1 | MIT | [Paketquelle](https://www.npmjs.com/package/@radix-ui/react-context/v/1.1.1) |
| @radix-ui/react-direction | 1.0.0 | MIT | [Paketquelle](https://www.npmjs.com/package/@radix-ui/react-direction/v/1.0.0) |
| @radix-ui/react-dismissable-layer | 1.1.5 | MIT | [Paketquelle](https://www.npmjs.com/package/@radix-ui/react-dismissable-layer/v/1.1.5) |
| @radix-ui/react-focus-guards | 1.1.1 | MIT | [Paketquelle](https://www.npmjs.com/package/@radix-ui/react-focus-guards/v/1.1.1) |
| @radix-ui/react-focus-scope | 1.1.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@radix-ui/react-focus-scope/v/1.1.2) |
| @radix-ui/react-id | 1.0.0 | MIT | [Paketquelle](https://www.npmjs.com/package/@radix-ui/react-id/v/1.0.0) |
| @radix-ui/react-id | 1.1.0 | MIT | [Paketquelle](https://www.npmjs.com/package/@radix-ui/react-id/v/1.1.0) |
| @radix-ui/react-popover | 1.1.6 | MIT | [Paketquelle](https://www.npmjs.com/package/@radix-ui/react-popover/v/1.1.6) |
| @radix-ui/react-popper | 1.2.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@radix-ui/react-popper/v/1.2.2) |
| @radix-ui/react-portal | 1.1.4 | MIT | [Paketquelle](https://www.npmjs.com/package/@radix-ui/react-portal/v/1.1.4) |
| @radix-ui/react-presence | 1.0.0 | MIT | [Paketquelle](https://www.npmjs.com/package/@radix-ui/react-presence/v/1.0.0) |
| @radix-ui/react-presence | 1.1.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@radix-ui/react-presence/v/1.1.2) |
| @radix-ui/react-primitive | 1.0.1 | MIT | [Paketquelle](https://www.npmjs.com/package/@radix-ui/react-primitive/v/1.0.1) |
| @radix-ui/react-primitive | 2.0.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@radix-ui/react-primitive/v/2.0.2) |
| @radix-ui/react-roving-focus | 1.0.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@radix-ui/react-roving-focus/v/1.0.2) |
| @radix-ui/react-slot | 1.0.1 | MIT | [Paketquelle](https://www.npmjs.com/package/@radix-ui/react-slot/v/1.0.1) |
| @radix-ui/react-slot | 1.1.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@radix-ui/react-slot/v/1.1.2) |
| @radix-ui/react-tabs | 1.0.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@radix-ui/react-tabs/v/1.0.2) |
| @radix-ui/react-use-callback-ref | 1.0.0 | MIT | [Paketquelle](https://www.npmjs.com/package/@radix-ui/react-use-callback-ref/v/1.0.0) |
| @radix-ui/react-use-callback-ref | 1.1.0 | MIT | [Paketquelle](https://www.npmjs.com/package/@radix-ui/react-use-callback-ref/v/1.1.0) |
| @radix-ui/react-use-controllable-state | 1.0.0 | MIT | [Paketquelle](https://www.npmjs.com/package/@radix-ui/react-use-controllable-state/v/1.0.0) |
| @radix-ui/react-use-controllable-state | 1.1.0 | MIT | [Paketquelle](https://www.npmjs.com/package/@radix-ui/react-use-controllable-state/v/1.1.0) |
| @radix-ui/react-use-escape-keydown | 1.1.0 | MIT | [Paketquelle](https://www.npmjs.com/package/@radix-ui/react-use-escape-keydown/v/1.1.0) |
| @radix-ui/react-use-layout-effect | 1.0.0 | MIT | [Paketquelle](https://www.npmjs.com/package/@radix-ui/react-use-layout-effect/v/1.0.0) |
| @radix-ui/react-use-layout-effect | 1.1.0 | MIT | [Paketquelle](https://www.npmjs.com/package/@radix-ui/react-use-layout-effect/v/1.1.0) |
| @radix-ui/react-use-rect | 1.1.0 | MIT | [Paketquelle](https://www.npmjs.com/package/@radix-ui/react-use-rect/v/1.1.0) |
| @radix-ui/react-use-size | 1.1.0 | MIT | [Paketquelle](https://www.npmjs.com/package/@radix-ui/react-use-size/v/1.1.0) |
| @radix-ui/rect | 1.1.0 | MIT | [Paketquelle](https://www.npmjs.com/package/@radix-ui/rect/v/1.1.0) |
| @rolldown/pluginutils | 1.0.0-beta.27 | MIT | [Paketquelle](https://www.npmjs.com/package/@rolldown/pluginutils/v/1.0.0-beta.27) |
| @rollup/rollup-android-arm-eabi | 4.68.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@rollup/rollup-android-arm-eabi/v/4.68.2) |
| @rollup/rollup-android-arm64 | 4.68.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@rollup/rollup-android-arm64/v/4.68.2) |
| @rollup/rollup-android-x64 | 4.68.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@rollup/rollup-android-x64/v/4.68.2) |
| @rollup/rollup-darwin-arm64 | 4.68.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@rollup/rollup-darwin-arm64/v/4.68.2) |
| @rollup/rollup-darwin-x64 | 4.68.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@rollup/rollup-darwin-x64/v/4.68.2) |
| @rollup/rollup-freebsd-arm64 | 4.68.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@rollup/rollup-freebsd-arm64/v/4.68.2) |
| @rollup/rollup-freebsd-x64 | 4.68.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@rollup/rollup-freebsd-x64/v/4.68.2) |
| @rollup/rollup-linux-arm-gnueabihf | 4.68.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@rollup/rollup-linux-arm-gnueabihf/v/4.68.2) |
| @rollup/rollup-linux-arm-musleabihf | 4.68.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@rollup/rollup-linux-arm-musleabihf/v/4.68.2) |
| @rollup/rollup-linux-arm64-gnu | 4.68.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@rollup/rollup-linux-arm64-gnu/v/4.68.2) |
| @rollup/rollup-linux-arm64-musl | 4.68.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@rollup/rollup-linux-arm64-musl/v/4.68.2) |
| @rollup/rollup-linux-loong64-gnu | 4.68.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@rollup/rollup-linux-loong64-gnu/v/4.68.2) |
| @rollup/rollup-linux-loong64-musl | 4.68.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@rollup/rollup-linux-loong64-musl/v/4.68.2) |
| @rollup/rollup-linux-ppc64-gnu | 4.68.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@rollup/rollup-linux-ppc64-gnu/v/4.68.2) |
| @rollup/rollup-linux-ppc64-musl | 4.68.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@rollup/rollup-linux-ppc64-musl/v/4.68.2) |
| @rollup/rollup-linux-riscv64-gnu | 4.68.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@rollup/rollup-linux-riscv64-gnu/v/4.68.2) |
| @rollup/rollup-linux-riscv64-musl | 4.68.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@rollup/rollup-linux-riscv64-musl/v/4.68.2) |
| @rollup/rollup-linux-s390x-gnu | 4.68.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@rollup/rollup-linux-s390x-gnu/v/4.68.2) |
| @rollup/rollup-linux-x64-gnu | 4.68.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@rollup/rollup-linux-x64-gnu/v/4.68.2) |
| @rollup/rollup-linux-x64-musl | 4.68.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@rollup/rollup-linux-x64-musl/v/4.68.2) |
| @rollup/rollup-openbsd-x64 | 4.68.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@rollup/rollup-openbsd-x64/v/4.68.2) |
| @rollup/rollup-openharmony-arm64 | 4.68.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@rollup/rollup-openharmony-arm64/v/4.68.2) |
| @rollup/rollup-win32-arm64-msvc | 4.68.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@rollup/rollup-win32-arm64-msvc/v/4.68.2) |
| @rollup/rollup-win32-ia32-msvc | 4.68.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@rollup/rollup-win32-ia32-msvc/v/4.68.2) |
| @rollup/rollup-win32-x64-gnu | 4.68.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@rollup/rollup-win32-x64-gnu/v/4.68.2) |
| @rollup/rollup-win32-x64-msvc | 4.68.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@rollup/rollup-win32-x64-msvc/v/4.68.2) |
| @testing-library/dom | 10.4.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@testing-library/dom/v/10.4.2) |
| @testing-library/jest-dom | 6.9.1 | MIT | [Paketquelle](https://www.npmjs.com/package/@testing-library/jest-dom/v/6.9.1) |
| @testing-library/react | 16.3.3 | MIT | [Paketquelle](https://www.npmjs.com/package/@testing-library/react/v/16.3.3) |
| @types/aria-query | 5.0.4 | MIT | [Paketquelle](https://www.npmjs.com/package/@types/aria-query/v/5.0.4) |
| @types/babel__core | 7.20.5 | MIT | [Paketquelle](https://www.npmjs.com/package/@types/babel__core/v/7.20.5) |
| @types/babel__generator | 7.27.0 | MIT | [Paketquelle](https://www.npmjs.com/package/@types/babel__generator/v/7.27.0) |
| @types/babel__template | 7.4.4 | MIT | [Paketquelle](https://www.npmjs.com/package/@types/babel__template/v/7.4.4) |
| @types/babel__traverse | 7.28.0 | MIT | [Paketquelle](https://www.npmjs.com/package/@types/babel__traverse/v/7.28.0) |
| @types/chai | 5.2.3 | MIT | [Paketquelle](https://www.npmjs.com/package/@types/chai/v/5.2.3) |
| @types/d3 | 7.4.3 | MIT | [Paketquelle](https://www.npmjs.com/package/@types/d3/v/7.4.3) |
| @types/d3-array | 3.2.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@types/d3-array/v/3.2.2) |
| @types/d3-axis | 3.0.6 | MIT | [Paketquelle](https://www.npmjs.com/package/@types/d3-axis/v/3.0.6) |
| @types/d3-brush | 3.0.6 | MIT | [Paketquelle](https://www.npmjs.com/package/@types/d3-brush/v/3.0.6) |
| @types/d3-chord | 3.0.6 | MIT | [Paketquelle](https://www.npmjs.com/package/@types/d3-chord/v/3.0.6) |
| @types/d3-color | 3.1.3 | MIT | [Paketquelle](https://www.npmjs.com/package/@types/d3-color/v/3.1.3) |
| @types/d3-contour | 3.0.6 | MIT | [Paketquelle](https://www.npmjs.com/package/@types/d3-contour/v/3.0.6) |
| @types/d3-delaunay | 6.0.4 | MIT | [Paketquelle](https://www.npmjs.com/package/@types/d3-delaunay/v/6.0.4) |
| @types/d3-dispatch | 3.0.7 | MIT | [Paketquelle](https://www.npmjs.com/package/@types/d3-dispatch/v/3.0.7) |
| @types/d3-drag | 3.0.7 | MIT | [Paketquelle](https://www.npmjs.com/package/@types/d3-drag/v/3.0.7) |
| @types/d3-dsv | 3.0.7 | MIT | [Paketquelle](https://www.npmjs.com/package/@types/d3-dsv/v/3.0.7) |
| @types/d3-ease | 3.0.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@types/d3-ease/v/3.0.2) |
| @types/d3-fetch | 3.0.7 | MIT | [Paketquelle](https://www.npmjs.com/package/@types/d3-fetch/v/3.0.7) |
| @types/d3-force | 3.0.10 | MIT | [Paketquelle](https://www.npmjs.com/package/@types/d3-force/v/3.0.10) |
| @types/d3-format | 3.0.4 | MIT | [Paketquelle](https://www.npmjs.com/package/@types/d3-format/v/3.0.4) |
| @types/d3-geo | 3.1.1 | MIT | [Paketquelle](https://www.npmjs.com/package/@types/d3-geo/v/3.1.1) |
| @types/d3-hierarchy | 3.1.7 | MIT | [Paketquelle](https://www.npmjs.com/package/@types/d3-hierarchy/v/3.1.7) |
| @types/d3-interpolate | 3.0.4 | MIT | [Paketquelle](https://www.npmjs.com/package/@types/d3-interpolate/v/3.0.4) |
| @types/d3-path | 3.1.1 | MIT | [Paketquelle](https://www.npmjs.com/package/@types/d3-path/v/3.1.1) |
| @types/d3-polygon | 3.0.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@types/d3-polygon/v/3.0.2) |
| @types/d3-quadtree | 3.0.6 | MIT | [Paketquelle](https://www.npmjs.com/package/@types/d3-quadtree/v/3.0.6) |
| @types/d3-random | 3.0.4 | MIT | [Paketquelle](https://www.npmjs.com/package/@types/d3-random/v/3.0.4) |
| @types/d3-scale | 4.0.9 | MIT | [Paketquelle](https://www.npmjs.com/package/@types/d3-scale/v/4.0.9) |
| @types/d3-scale-chromatic | 3.1.0 | MIT | [Paketquelle](https://www.npmjs.com/package/@types/d3-scale-chromatic/v/3.1.0) |
| @types/d3-selection | 3.0.14 | MIT | [Paketquelle](https://www.npmjs.com/package/@types/d3-selection/v/3.0.14) |
| @types/d3-shape | 3.2.0 | MIT | [Paketquelle](https://www.npmjs.com/package/@types/d3-shape/v/3.2.0) |
| @types/d3-time | 3.0.4 | MIT | [Paketquelle](https://www.npmjs.com/package/@types/d3-time/v/3.0.4) |
| @types/d3-time-format | 4.0.3 | MIT | [Paketquelle](https://www.npmjs.com/package/@types/d3-time-format/v/4.0.3) |
| @types/d3-timer | 3.0.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@types/d3-timer/v/3.0.2) |
| @types/d3-transition | 3.0.9 | MIT | [Paketquelle](https://www.npmjs.com/package/@types/d3-transition/v/3.0.9) |
| @types/d3-zoom | 3.0.9 | MIT | [Paketquelle](https://www.npmjs.com/package/@types/d3-zoom/v/3.0.9) |
| @types/deep-eql | 4.0.2 | MIT | [Paketquelle](https://www.npmjs.com/package/@types/deep-eql/v/4.0.2) |
| @types/estree | 1.0.10 | MIT | [Paketquelle](https://www.npmjs.com/package/@types/estree/v/1.0.10) |
| @types/geojson | 7946.0.16 | MIT | [Paketquelle](https://www.npmjs.com/package/@types/geojson/v/7946.0.16) |
| @types/react | 19.3.0 | MIT | [Paketquelle](https://www.npmjs.com/package/@types/react/v/19.3.0) |
| @types/react-dom | 19.3.0 | MIT | [Paketquelle](https://www.npmjs.com/package/@types/react-dom/v/19.3.0) |
| @types/react-transition-group | 4.4.12 | MIT | [Paketquelle](https://www.npmjs.com/package/@types/react-transition-group/v/4.4.12) |
| @types/trusted-types | 2.0.7 | MIT | [Paketquelle](https://www.npmjs.com/package/@types/trusted-types/v/2.0.7) |
| @upsetjs/venn.js | 2.0.0 | MIT | [Paketquelle](https://www.npmjs.com/package/@upsetjs/venn.js/v/2.0.0) |
| @vitejs/plugin-react | 4.7.0 | MIT | [Paketquelle](https://www.npmjs.com/package/@vitejs/plugin-react/v/4.7.0) |
| @vitest/coverage-v8 | 5.1.0 | MIT | [Paketquelle](https://www.npmjs.com/package/@vitest/coverage-v8/v/5.1.0) |
| @vitest/istanbul-lib-coverage | 2.1.1 | MIT | [Paketquelle](https://www.npmjs.com/package/@vitest/istanbul-lib-coverage/v/2.1.1) |
| @vitest/istanbul-lib-report | 2.1.1 | MIT | [Paketquelle](https://www.npmjs.com/package/@vitest/istanbul-lib-report/v/2.1.1) |
| @vitest/mocker | 5.1.0 | MIT | [Paketquelle](https://www.npmjs.com/package/@vitest/mocker/v/5.1.0) |
| @vitest/spy | 5.1.0 | MIT | [Paketquelle](https://www.npmjs.com/package/@vitest/spy/v/5.1.0) |
| ansi-regex | 5.0.1 | MIT | [Paketquelle](https://www.npmjs.com/package/ansi-regex/v/5.0.1) |
| ansi-styles | 5.2.0 | MIT | [Paketquelle](https://www.npmjs.com/package/ansi-styles/v/5.2.0) |
| anymatch | 3.1.3 | ISC | [Paketquelle](https://www.npmjs.com/package/anymatch/v/3.1.3) |
| aria-hidden | 1.2.6 | MIT | [Paketquelle](https://www.npmjs.com/package/aria-hidden/v/1.2.6) |
| aria-query | 5.3.0 | Apache-2.0 | [Paketquelle](https://www.npmjs.com/package/aria-query/v/5.3.0) |
| assertion-error | 2.0.1 | MIT | [Paketquelle](https://www.npmjs.com/package/assertion-error/v/2.0.1) |
| ast-v8-to-istanbul | 1.0.8 | MIT | [Paketquelle](https://www.npmjs.com/package/ast-v8-to-istanbul/v/1.0.8) |
| baseline-browser-mapping | 2.11.36 | Apache-2.0 | [Paketquelle](https://www.npmjs.com/package/baseline-browser-mapping/v/2.11.36) |
| bcp-47 | 2.1.2 | MIT | [Paketquelle](https://www.npmjs.com/package/bcp-47/v/2.1.2) |
| bcp-47-match | 2.0.3 | MIT | [Paketquelle](https://www.npmjs.com/package/bcp-47-match/v/2.0.3) |
| binary-extensions | 2.3.0 | MIT | [Paketquelle](https://www.npmjs.com/package/binary-extensions/v/2.3.0) |
| braces | 3.0.3 | MIT | [Paketquelle](https://www.npmjs.com/package/braces/v/3.0.3) |
| browser-fs-access | 0.29.1 | Apache-2.0 | [Paketquelle](https://www.npmjs.com/package/browser-fs-access/v/0.29.1) |
| browserslist | 4.29.5 | MIT | [Paketquelle](https://www.npmjs.com/package/browserslist/v/4.29.5) |
| caniuse-lite | 1.0.30001826 | CC-BY-4.0 | [Paketquelle](https://www.npmjs.com/package/caniuse-lite/v/1.0.30001826) |
| canvas-roundrect-polyfill | 0.0.1 | MIT | [Paketquelle](https://www.npmjs.com/package/canvas-roundrect-polyfill/v/0.0.1) |
| chai | 6.3.0 | MIT | [Paketquelle](https://www.npmjs.com/package/chai/v/6.3.0) |
| chevrotain | 11.0.3 | Apache-2.0 | [Paketquelle](https://www.npmjs.com/package/chevrotain/v/11.0.3) |
| chevrotain | 13.2.0 | Apache-2.0 | [Paketquelle](https://www.npmjs.com/package/chevrotain/v/13.2.0) |
| chevrotain-allstar | 0.3.1 | MIT | [Paketquelle](https://www.npmjs.com/package/chevrotain-allstar/v/0.3.1) |
| chokidar | 3.6.0 | MIT | [Paketquelle](https://www.npmjs.com/package/chokidar/v/3.6.0) |
| clsx | 1.1.1 | MIT | [Paketquelle](https://www.npmjs.com/package/clsx/v/1.1.1) |
| commander | 15.1.0 | MIT | [Paketquelle](https://www.npmjs.com/package/commander/v/15.1.0) |
| commander | 7.2.0 | MIT | [Paketquelle](https://www.npmjs.com/package/commander/v/7.2.0) |
| convert-source-map | 2.0.0 | MIT | [Paketquelle](https://www.npmjs.com/package/convert-source-map/v/2.0.0) |
| cookie | 1.1.1 | MIT | [Paketquelle](https://www.npmjs.com/package/cookie/v/1.1.1) |
| cose-base | 1.0.3 | MIT | [Paketquelle](https://www.npmjs.com/package/cose-base/v/1.0.3) |
| cose-base | 2.2.0 | MIT | [Paketquelle](https://www.npmjs.com/package/cose-base/v/2.2.0) |
| crc-32 | 0.3.0 | Apache-2.0 | [Paketquelle](https://www.npmjs.com/package/crc-32/v/0.3.0) |
| cross-env | 7.0.3 | MIT | [Paketquelle](https://www.npmjs.com/package/cross-env/v/7.0.3) |
| cross-spawn | 7.1.2 | MIT | [Paketquelle](https://www.npmjs.com/package/cross-spawn/v/7.1.2) |
| css.escape | 1.5.1 | MIT | [Paketquelle](https://www.npmjs.com/package/css.escape/v/1.5.1) |
| csstype | 3.2.3 | MIT | [Paketquelle](https://www.npmjs.com/package/csstype/v/3.2.3) |
| cytoscape | 3.35.0 | MIT | [Paketquelle](https://www.npmjs.com/package/cytoscape/v/3.35.0) |
| cytoscape-cose-bilkent | 4.1.0 | MIT | [Paketquelle](https://www.npmjs.com/package/cytoscape-cose-bilkent/v/4.1.0) |
| cytoscape-fcose | 2.2.0 | MIT | [Paketquelle](https://www.npmjs.com/package/cytoscape-fcose/v/2.2.0) |
| d3 | 7.9.2 | ISC | [Paketquelle](https://www.npmjs.com/package/d3/v/7.9.2) |
| d3-array | 2.12.1 | BSD-3-Clause | [Paketquelle](https://www.npmjs.com/package/d3-array/v/2.12.1) |
| d3-array | 3.2.5 | ISC | [Paketquelle](https://www.npmjs.com/package/d3-array/v/3.2.5) |
| d3-axis | 3.0.1 | ISC | [Paketquelle](https://www.npmjs.com/package/d3-axis/v/3.0.1) |
| d3-brush | 3.0.1 | ISC | [Paketquelle](https://www.npmjs.com/package/d3-brush/v/3.0.1) |
| d3-chord | 3.0.2 | ISC | [Paketquelle](https://www.npmjs.com/package/d3-chord/v/3.0.2) |
| d3-color | 3.1.1 | ISC | [Paketquelle](https://www.npmjs.com/package/d3-color/v/3.1.1) |
| d3-contour | 4.0.3 | ISC | [Paketquelle](https://www.npmjs.com/package/d3-contour/v/4.0.3) |
| d3-delaunay | 6.0.6 | ISC | [Paketquelle](https://www.npmjs.com/package/d3-delaunay/v/6.0.6) |
| d3-dispatch | 3.0.2 | ISC | [Paketquelle](https://www.npmjs.com/package/d3-dispatch/v/3.0.2) |
| d3-drag | 3.0.1 | ISC | [Paketquelle](https://www.npmjs.com/package/d3-drag/v/3.0.1) |
| d3-dsv | 3.0.2 | ISC | [Paketquelle](https://www.npmjs.com/package/d3-dsv/v/3.0.2) |
| d3-ease | 3.0.2 | BSD-3-Clause | [Paketquelle](https://www.npmjs.com/package/d3-ease/v/3.0.2) |
| d3-fetch | 3.0.2 | ISC | [Paketquelle](https://www.npmjs.com/package/d3-fetch/v/3.0.2) |
| d3-force | 3.0.1 | ISC | [Paketquelle](https://www.npmjs.com/package/d3-force/v/3.0.1) |
| d3-format | 3.1.3 | ISC | [Paketquelle](https://www.npmjs.com/package/d3-format/v/3.1.3) |
| d3-geo | 3.1.2 | ISC | [Paketquelle](https://www.npmjs.com/package/d3-geo/v/3.1.2) |
| d3-hierarchy | 3.1.3 | ISC | [Paketquelle](https://www.npmjs.com/package/d3-hierarchy/v/3.1.3) |
| d3-interpolate | 3.0.2 | ISC | [Paketquelle](https://www.npmjs.com/package/d3-interpolate/v/3.0.2) |
| d3-path | 1.0.9 | BSD-3-Clause | [Paketquelle](https://www.npmjs.com/package/d3-path/v/1.0.9) |
| d3-path | 3.1.1 | ISC | [Paketquelle](https://www.npmjs.com/package/d3-path/v/3.1.1) |
| d3-polygon | 3.0.2 | ISC | [Paketquelle](https://www.npmjs.com/package/d3-polygon/v/3.0.2) |
| d3-quadtree | 3.0.2 | ISC | [Paketquelle](https://www.npmjs.com/package/d3-quadtree/v/3.0.2) |
| d3-random | 3.0.2 | ISC | [Paketquelle](https://www.npmjs.com/package/d3-random/v/3.0.2) |
| d3-sankey | 0.12.3 | BSD-3-Clause | [Paketquelle](https://www.npmjs.com/package/d3-sankey/v/0.12.3) |
| d3-scale | 4.0.3 | ISC | [Paketquelle](https://www.npmjs.com/package/d3-scale/v/4.0.3) |
| d3-scale-chromatic | 3.1.1 | ISC | [Paketquelle](https://www.npmjs.com/package/d3-scale-chromatic/v/3.1.1) |
| d3-selection | 3.0.1 | ISC | [Paketquelle](https://www.npmjs.com/package/d3-selection/v/3.0.1) |
| d3-shape | 1.3.7 | BSD-3-Clause | [Paketquelle](https://www.npmjs.com/package/d3-shape/v/1.3.7) |
| d3-shape | 3.2.1 | ISC | [Paketquelle](https://www.npmjs.com/package/d3-shape/v/3.2.1) |
| d3-time | 3.1.1 | ISC | [Paketquelle](https://www.npmjs.com/package/d3-time/v/3.1.1) |
| d3-time-format | 4.1.1 | ISC | [Paketquelle](https://www.npmjs.com/package/d3-time-format/v/4.1.1) |
| d3-timer | 3.0.2 | ISC | [Paketquelle](https://www.npmjs.com/package/d3-timer/v/3.0.2) |
| d3-transition | 3.0.2 | ISC | [Paketquelle](https://www.npmjs.com/package/d3-transition/v/3.0.2) |
| d3-zoom | 3.0.1 | ISC | [Paketquelle](https://www.npmjs.com/package/d3-zoom/v/3.0.1) |
| dagre-d3-es | 7.0.14 | MIT | [Paketquelle](https://www.npmjs.com/package/dagre-d3-es/v/7.0.14) |
| data-urls | 8.0.0 | MIT | [Paketquelle](https://www.npmjs.com/package/data-urls/v/8.0.0) |
| dayjs | 1.11.23 | MIT | [Paketquelle](https://www.npmjs.com/package/dayjs/v/1.11.23) |
| debug | 4.4.3 | MIT | [Paketquelle](https://www.npmjs.com/package/debug/v/4.4.3) |
| decimal.js | 10.6.0 | MIT | [Paketquelle](https://www.npmjs.com/package/decimal.js/v/10.6.0) |
| delaunator | 5.1.0 | ISC | [Paketquelle](https://www.npmjs.com/package/delaunator/v/5.1.0) |
| dequal | 2.0.3 | MIT | [Paketquelle](https://www.npmjs.com/package/dequal/v/2.0.3) |
| detect-node-es | 1.1.0 | MIT | [Paketquelle](https://www.npmjs.com/package/detect-node-es/v/1.1.0) |
| dom-accessibility-api | 0.5.16 | MIT | [Paketquelle](https://www.npmjs.com/package/dom-accessibility-api/v/0.5.16) |
| dom-accessibility-api | 0.6.3 | MIT | [Paketquelle](https://www.npmjs.com/package/dom-accessibility-api/v/0.6.3) |
| dom-helpers | 5.2.1 | MIT | [Paketquelle](https://www.npmjs.com/package/dom-helpers/v/5.2.1) |
| dompurify | 3.5.1 | (MPL-2.0 OR Apache-2.0) | [Paketquelle](https://www.npmjs.com/package/dompurify/v/3.5.1) |
| electron-to-chromium | 1.5.483 | ISC | [Paketquelle](https://www.npmjs.com/package/electron-to-chromium/v/1.5.483) |
| elkjs | 0.12.2 | EPL-2.0 OR GPL-3.0-or-later | [Paketquelle](https://www.npmjs.com/package/elkjs/v/0.12.2) |
| entities | 9.0.0 | BSD-2-Clause | [Paketquelle](https://www.npmjs.com/package/entities/v/9.0.0) |
| es-module-lexer | 2.3.2 | MIT | [Paketquelle](https://www.npmjs.com/package/es-module-lexer/v/2.3.2) |
| es-toolkit | 1.53.2 | MIT | [Paketquelle](https://www.npmjs.com/package/es-toolkit/v/1.53.2) |
| es6-promise-pool | 2.5.0 | MIT | [Paketquelle](https://www.npmjs.com/package/es6-promise-pool/v/2.5.0) |
| esbuild | 0.25.12 | MIT | [Paketquelle](https://www.npmjs.com/package/esbuild/v/0.25.12) |
| escalade | 3.2.0 | MIT | [Paketquelle](https://www.npmjs.com/package/escalade/v/3.2.0) |
| estree-walker | 3.0.3 | MIT | [Paketquelle](https://www.npmjs.com/package/estree-walker/v/3.0.3) |
| expect-type | 1.4.0 | Apache-2.0 | [Paketquelle](https://www.npmjs.com/package/expect-type/v/1.4.0) |
| fastdom | 1.0.12 | MIT | [Paketquelle](https://www.npmjs.com/package/fastdom/v/1.0.12) |
| fdir | 6.5.0 | MIT | [Paketquelle](https://www.npmjs.com/package/fdir/v/6.5.0) |
| fill-range | 7.1.1 | MIT | [Paketquelle](https://www.npmjs.com/package/fill-range/v/7.1.1) |
| fractional-indexing | 3.2.0 | CC0-1.0 | [Paketquelle](https://www.npmjs.com/package/fractional-indexing/v/3.2.0) |
| fsevents | 2.3.3 | MIT | [Paketquelle](https://www.npmjs.com/package/fsevents/v/2.3.3) |
| fuzzy | 0.1.3 | MIT | [Paketquelle](https://www.npmjs.com/package/fuzzy/v/0.1.3) |
| gensync | 1.0.0-beta.2 | MIT | [Paketquelle](https://www.npmjs.com/package/gensync/v/1.0.0-beta.2) |
| get-nonce | 1.0.1 | MIT | [Paketquelle](https://www.npmjs.com/package/get-nonce/v/1.0.1) |
| glob-parent | 5.1.2 | ISC | [Paketquelle](https://www.npmjs.com/package/glob-parent/v/5.1.2) |
| glur | 1.1.2 | MIT | [Paketquelle](https://www.npmjs.com/package/glur/v/1.1.2) |
| hachure-fill | 0.5.2 | MIT | [Paketquelle](https://www.npmjs.com/package/hachure-fill/v/0.5.2) |
| html-encoding-sniffer | 7.0.0 | MIT | [Paketquelle](https://www.npmjs.com/package/html-encoding-sniffer/v/7.0.0) |
| iconv-lite | 0.6.3 | MIT | [Paketquelle](https://www.npmjs.com/package/iconv-lite/v/0.6.3) |
| image-blob-reduce | 3.0.1 | MIT | [Paketquelle](https://www.npmjs.com/package/image-blob-reduce/v/3.0.1) |
| immutable | 4.3.9 | MIT | [Paketquelle](https://www.npmjs.com/package/immutable/v/4.3.9) |
| import-meta-resolve | 4.2.0 | MIT | [Paketquelle](https://www.npmjs.com/package/import-meta-resolve/v/4.2.0) |
| indent-string | 4.0.0 | MIT | [Paketquelle](https://www.npmjs.com/package/indent-string/v/4.0.0) |
| inherits | 2.0.4 | ISC | [Paketquelle](https://www.npmjs.com/package/inherits/v/2.0.4) |
| internmap | 1.0.1 | ISC | [Paketquelle](https://www.npmjs.com/package/internmap/v/1.0.1) |
| internmap | 2.0.3 | ISC | [Paketquelle](https://www.npmjs.com/package/internmap/v/2.0.3) |
| is-alphabetical | 2.0.1 | MIT | [Paketquelle](https://www.npmjs.com/package/is-alphabetical/v/2.0.1) |
| is-alphanumerical | 2.0.1 | MIT | [Paketquelle](https://www.npmjs.com/package/is-alphanumerical/v/2.0.1) |
| is-binary-path | 2.1.0 | MIT | [Paketquelle](https://www.npmjs.com/package/is-binary-path/v/2.1.0) |
| is-decimal | 2.0.1 | MIT | [Paketquelle](https://www.npmjs.com/package/is-decimal/v/2.0.1) |
| is-extglob | 2.1.1 | MIT | [Paketquelle](https://www.npmjs.com/package/is-extglob/v/2.1.1) |
| is-glob | 4.0.3 | MIT | [Paketquelle](https://www.npmjs.com/package/is-glob/v/4.0.3) |
| is-number | 7.0.0 | MIT | [Paketquelle](https://www.npmjs.com/package/is-number/v/7.0.0) |
| is-potential-custom-element-name | 1.0.1 | MIT | [Paketquelle](https://www.npmjs.com/package/is-potential-custom-element-name/v/1.0.1) |
| isexe | 2.0.0 | ISC | [Paketquelle](https://www.npmjs.com/package/isexe/v/2.0.0) |
| jotai | 2.11.0 | MIT | [Paketquelle](https://www.npmjs.com/package/jotai/v/2.11.0) |
| jotai-scope | 0.7.2 | MIT | [Paketquelle](https://www.npmjs.com/package/jotai-scope/v/0.7.2) |
| js-tokens | 10.0.2 | MIT | [Paketquelle](https://www.npmjs.com/package/js-tokens/v/10.0.2) |
| js-tokens | 4.0.0 | MIT | [Paketquelle](https://www.npmjs.com/package/js-tokens/v/4.0.0) |
| jsdom | 31.0.1 | MIT | [Paketquelle](https://www.npmjs.com/package/jsdom/v/31.0.1) |
| jsesc | 3.1.0 | MIT | [Paketquelle](https://www.npmjs.com/package/jsesc/v/3.1.0) |
| json5 | 2.2.3 | MIT | [Paketquelle](https://www.npmjs.com/package/json5/v/2.2.3) |
| katex | 0.18.10 | MIT | [Paketquelle](https://www.npmjs.com/package/katex/v/0.18.10) |
| khroma | 2.1.0 | MIT | [Paketquelle](https://www.npmjs.com/package/khroma/v/2.1.0) |
| langium | 3.3.1 | MIT | [Paketquelle](https://www.npmjs.com/package/langium/v/3.3.1) |
| layout-base | 1.0.2 | MIT | [Paketquelle](https://www.npmjs.com/package/layout-base/v/1.0.2) |
| layout-base | 2.0.1 | MIT | [Paketquelle](https://www.npmjs.com/package/layout-base/v/2.0.1) |
| lodash-es | 4.18.1 | MIT | [Paketquelle](https://www.npmjs.com/package/lodash-es/v/4.18.1) |
| lodash.debounce | 4.0.8 | MIT | [Paketquelle](https://www.npmjs.com/package/lodash.debounce/v/4.0.8) |
| lodash.throttle | 4.1.1 | MIT | [Paketquelle](https://www.npmjs.com/package/lodash.throttle/v/4.1.1) |
| loose-envify | 1.4.0 | MIT | [Paketquelle](https://www.npmjs.com/package/loose-envify/v/1.4.0) |
| lru-cache | 11.5.3 | BlueOak-1.0.0 | [Paketquelle](https://www.npmjs.com/package/lru-cache/v/11.5.3) |
| lru-cache | 5.1.1 | ISC | [Paketquelle](https://www.npmjs.com/package/lru-cache/v/5.1.1) |
| lz-string | 1.5.0 | MIT | [Paketquelle](https://www.npmjs.com/package/lz-string/v/1.5.0) |
| magic-string | 1.4.5 | MIT | [Paketquelle](https://www.npmjs.com/package/magic-string/v/1.4.5) |
| magicast | 0.5.5 | MIT | [Paketquelle](https://www.npmjs.com/package/magicast/v/0.5.5) |
| marked | 16.4.2 | MIT | [Paketquelle](https://www.npmjs.com/package/marked/v/16.4.2) |
| mermaid | 11.17.2 | MIT | [Paketquelle](https://www.npmjs.com/package/mermaid/v/11.17.2) |
| mermaid | 12.4.1 | MIT | [Paketquelle](https://www.npmjs.com/package/mermaid/v/12.4.1) |
| min-indent | 1.0.1 | MIT | [Paketquelle](https://www.npmjs.com/package/min-indent/v/1.0.1) |
| ms | 2.1.3 | MIT | [Paketquelle](https://www.npmjs.com/package/ms/v/2.1.3) |
| multimath | 2.0.0 | MIT | [Paketquelle](https://www.npmjs.com/package/multimath/v/2.0.0) |
| nanoid | 3.3.20 | MIT | [Paketquelle](https://www.npmjs.com/package/nanoid/v/3.3.20) |
| node-releases | 2.0.63 | MIT | [Paketquelle](https://www.npmjs.com/package/node-releases/v/2.0.63) |
| normalize-path | 3.0.0 | MIT | [Paketquelle](https://www.npmjs.com/package/normalize-path/v/3.0.0) |
| object-assign | 4.1.1 | MIT | [Paketquelle](https://www.npmjs.com/package/object-assign/v/4.1.1) |
| obug | 3.0.0 | MIT | [Paketquelle](https://www.npmjs.com/package/obug/v/3.0.0) |
| open-color | 1.9.1 | MIT | [Paketquelle](https://www.npmjs.com/package/open-color/v/1.9.1) |
| oxlint | 0.15.15 | MIT | [Paketquelle](https://www.npmjs.com/package/oxlint/v/0.15.15) |
| package-manager-detector | 1.10.0 | MIT | [Paketquelle](https://www.npmjs.com/package/package-manager-detector/v/1.10.0) |
| pako | 2.0.3 | (MIT AND Zlib) | [Paketquelle](https://www.npmjs.com/package/pako/v/2.0.3) |
| parse5 | 8.1.1 | MIT | [Paketquelle](https://www.npmjs.com/package/parse5/v/8.1.1) |
| parse5-parser-stream | 8.1.1 | MIT | [Paketquelle](https://www.npmjs.com/package/parse5-parser-stream/v/8.1.1) |
| path-data-parser | 0.1.0 | MIT | [Paketquelle](https://www.npmjs.com/package/path-data-parser/v/0.1.0) |
| path-key | 3.1.1 | MIT | [Paketquelle](https://www.npmjs.com/package/path-key/v/3.1.1) |
| perfect-freehand | 1.2.0 | MIT | [Paketquelle](https://www.npmjs.com/package/perfect-freehand/v/1.2.0) |
| pica | 7.1.1 | MIT | [Paketquelle](https://www.npmjs.com/package/pica/v/7.1.1) |
| picocolors | 1.1.1 | ISC | [Paketquelle](https://www.npmjs.com/package/picocolors/v/1.1.1) |
| picomatch | 2.3.2 | MIT | [Paketquelle](https://www.npmjs.com/package/picomatch/v/2.3.2) |
| picomatch | 4.0.7 | MIT | [Paketquelle](https://www.npmjs.com/package/picomatch/v/4.0.7) |
| png-chunk-text | 1.0.0 | MIT | [Paketquelle](https://www.npmjs.com/package/png-chunk-text/v/1.0.0) |
| png-chunks-encode | 1.0.0 | MIT | [Paketquelle](https://www.npmjs.com/package/png-chunks-encode/v/1.0.0) |
| png-chunks-extract | 1.0.0 | MIT | [Paketquelle](https://www.npmjs.com/package/png-chunks-extract/v/1.0.0) |
| points-on-curve | 0.2.0 | MIT | [Paketquelle](https://www.npmjs.com/package/points-on-curve/v/0.2.0) |
| points-on-curve | 1.0.1 | MIT | [Paketquelle](https://www.npmjs.com/package/points-on-curve/v/1.0.1) |
| points-on-path | 0.2.1 | MIT | [Paketquelle](https://www.npmjs.com/package/points-on-path/v/0.2.1) |
| postcss | 8.5.32 | MIT | [Paketquelle](https://www.npmjs.com/package/postcss/v/8.5.32) |
| pretty-format | 27.5.1 | MIT | [Paketquelle](https://www.npmjs.com/package/pretty-format/v/27.5.1) |
| primeflex | 3.3.1 | MIT | [Paketquelle](https://www.npmjs.com/package/primeflex/v/3.3.1) |
| primeicons | 7.0.0 | MIT | [Paketquelle](https://www.npmjs.com/package/primeicons/v/7.0.0) |
| primereact | 10.9.9 | MIT | [Paketquelle](https://www.npmjs.com/package/primereact/v/10.9.9) |
| prop-types | 15.8.1 | MIT | [Paketquelle](https://www.npmjs.com/package/prop-types/v/15.8.1) |
| punycode | 2.3.1 | MIT | [Paketquelle](https://www.npmjs.com/package/punycode/v/2.3.1) |
| pwacompat | 2.0.17 | Apache-2.0 | [Paketquelle](https://www.npmjs.com/package/pwacompat/v/2.0.17) |
| react | 19.3.1 | MIT | [Paketquelle](https://www.npmjs.com/package/react/v/19.3.1) |
| react-dom | 19.3.1 | MIT | [Paketquelle](https://www.npmjs.com/package/react-dom/v/19.3.1) |
| react-is | 16.13.1 | MIT | [Paketquelle](https://www.npmjs.com/package/react-is/v/16.13.1) |
| react-is | 17.0.2 | MIT | [Paketquelle](https://www.npmjs.com/package/react-is/v/17.0.2) |
| react-refresh | 0.17.0 | MIT | [Paketquelle](https://www.npmjs.com/package/react-refresh/v/0.17.0) |
| react-remove-scroll | 2.7.2 | MIT | [Paketquelle](https://www.npmjs.com/package/react-remove-scroll/v/2.7.2) |
| react-remove-scroll-bar | 2.3.8 | MIT | [Paketquelle](https://www.npmjs.com/package/react-remove-scroll-bar/v/2.3.8) |
| react-router | 7.18.5 | MIT | [Paketquelle](https://www.npmjs.com/package/react-router/v/7.18.5) |
| react-router-dom | 7.18.5 | MIT | [Paketquelle](https://www.npmjs.com/package/react-router-dom/v/7.18.5) |
| react-style-singleton | 2.2.3 | MIT | [Paketquelle](https://www.npmjs.com/package/react-style-singleton/v/2.2.3) |
| react-transition-group | 4.4.5 | BSD-3-Clause | [Paketquelle](https://www.npmjs.com/package/react-transition-group/v/4.4.5) |
| readdirp | 3.6.0 | MIT | [Paketquelle](https://www.npmjs.com/package/readdirp/v/3.6.0) |
| redent | 3.0.0 | MIT | [Paketquelle](https://www.npmjs.com/package/redent/v/3.0.0) |
| robust-predicates | 3.0.3 | Unlicense | [Paketquelle](https://www.npmjs.com/package/robust-predicates/v/3.0.3) |
| rollup | 4.68.2 | MIT | [Paketquelle](https://www.npmjs.com/package/rollup/v/4.68.2) |
| roughjs | 4.6.4 | MIT | [Paketquelle](https://www.npmjs.com/package/roughjs/v/4.6.4) |
| roughjs | 4.6.6 | MIT | [Paketquelle](https://www.npmjs.com/package/roughjs/v/4.6.6) |
| rw | 1.3.3 | BSD-3-Clause | [Paketquelle](https://www.npmjs.com/package/rw/v/1.3.3) |
| safer-buffer | 2.1.2 | MIT | [Paketquelle](https://www.npmjs.com/package/safer-buffer/v/2.1.2) |
| sass | 1.51.0 | MIT | [Paketquelle](https://www.npmjs.com/package/sass/v/1.51.0) |
| saxes | 6.0.0 | ISC | [Paketquelle](https://www.npmjs.com/package/saxes/v/6.0.0) |
| scheduler | 0.28.0 | MIT | [Paketquelle](https://www.npmjs.com/package/scheduler/v/0.28.0) |
| semver | 6.3.2 | ISC | [Paketquelle](https://www.npmjs.com/package/semver/v/6.3.2) |
| set-cookie-parser | 2.7.3 | MIT | [Paketquelle](https://www.npmjs.com/package/set-cookie-parser/v/2.7.3) |
| shebang-command | 2.0.0 | MIT | [Paketquelle](https://www.npmjs.com/package/shebang-command/v/2.0.0) |
| shebang-regex | 3.0.0 | MIT | [Paketquelle](https://www.npmjs.com/package/shebang-regex/v/3.0.0) |
| sliced | 1.0.1 | MIT | [Paketquelle](https://www.npmjs.com/package/sliced/v/1.0.1) |
| source-map-js | 1.2.2 | BSD-3-Clause | [Paketquelle](https://www.npmjs.com/package/source-map-js/v/1.2.2) |
| std-env | 4.3.0 | MIT | [Paketquelle](https://www.npmjs.com/package/std-env/v/4.3.0) |
| strictdom | 1.0.1 | MIT | [Paketquelle](https://www.npmjs.com/package/strictdom/v/1.0.1) |
| strip-indent | 3.0.0 | MIT | [Paketquelle](https://www.npmjs.com/package/strip-indent/v/3.0.0) |
| stylis | 4.4.0 | MIT | [Paketquelle](https://www.npmjs.com/package/stylis/v/4.4.0) |
| tinybench | 6.2.3 | MIT | [Paketquelle](https://www.npmjs.com/package/tinybench/v/6.2.3) |
| tinyexec | 1.3.1 | MIT | [Paketquelle](https://www.npmjs.com/package/tinyexec/v/1.3.1) |
| tinyglobby | 0.2.17 | MIT | [Paketquelle](https://www.npmjs.com/package/tinyglobby/v/0.2.17) |
| tinyrainbow | 3.2.0 | MIT | [Paketquelle](https://www.npmjs.com/package/tinyrainbow/v/3.2.0) |
| tldts | 7.5.2 | MIT | [Paketquelle](https://www.npmjs.com/package/tldts/v/7.5.2) |
| tldts-core | 7.5.2 | MIT | [Paketquelle](https://www.npmjs.com/package/tldts-core/v/7.5.2) |
| to-regex-range | 5.0.1 | MIT | [Paketquelle](https://www.npmjs.com/package/to-regex-range/v/5.0.1) |
| tough-cookie | 6.1.0 | BSD-3-Clause | [Paketquelle](https://www.npmjs.com/package/tough-cookie/v/6.1.0) |
| tr46 | 7.0.0 | MIT | [Paketquelle](https://www.npmjs.com/package/tr46/v/7.0.0) |
| ts-dedent | 2.3.0 | MIT | [Paketquelle](https://www.npmjs.com/package/ts-dedent/v/2.3.0) |
| tslib | 2.9.1 | 0BSD | [Paketquelle](https://www.npmjs.com/package/tslib/v/2.9.1) |
| tunnel-rat | 0.1.2 | MIT | [Paketquelle](https://www.npmjs.com/package/tunnel-rat/v/0.1.2) |
| typescript | 5.9.3 | Apache-2.0 | [Paketquelle](https://www.npmjs.com/package/typescript/v/5.9.3) |
| undici | 8.12.4 | MIT | [Paketquelle](https://www.npmjs.com/package/undici/v/8.12.4) |
| update-browserslist-db | 1.3.4 | MIT | [Paketquelle](https://www.npmjs.com/package/update-browserslist-db/v/1.3.4) |
| use-callback-ref | 1.3.3 | MIT | [Paketquelle](https://www.npmjs.com/package/use-callback-ref/v/1.3.3) |
| use-sidecar | 1.1.3 | MIT | [Paketquelle](https://www.npmjs.com/package/use-sidecar/v/1.1.3) |
| use-sync-external-store | 1.7.0 | MIT | [Paketquelle](https://www.npmjs.com/package/use-sync-external-store/v/1.7.0) |
| uuid | 14.0.3 | MIT | [Paketquelle](https://www.npmjs.com/package/uuid/v/14.0.3) |
| vite | 6.4.6 | MIT | [Paketquelle](https://www.npmjs.com/package/vite/v/6.4.6) |
| vitest | 5.1.0 | MIT | [Paketquelle](https://www.npmjs.com/package/vitest/v/5.1.0) |
| vscode-jsonrpc | 8.2.0 | MIT | [Paketquelle](https://www.npmjs.com/package/vscode-jsonrpc/v/8.2.0) |
| vscode-languageserver | 9.0.1 | MIT | [Paketquelle](https://www.npmjs.com/package/vscode-languageserver/v/9.0.1) |
| vscode-languageserver-protocol | 3.17.5 | MIT | [Paketquelle](https://www.npmjs.com/package/vscode-languageserver-protocol/v/3.17.5) |
| vscode-languageserver-textdocument | 1.0.16 | MIT | [Paketquelle](https://www.npmjs.com/package/vscode-languageserver-textdocument/v/1.0.16) |
| vscode-languageserver-types | 3.17.5 | MIT | [Paketquelle](https://www.npmjs.com/package/vscode-languageserver-types/v/3.17.5) |
| vscode-uri | 3.0.8 | MIT | [Paketquelle](https://www.npmjs.com/package/vscode-uri/v/3.0.8) |
| w3c-xmlserializer | 6.0.0 | MIT | [Paketquelle](https://www.npmjs.com/package/w3c-xmlserializer/v/6.0.0) |
| webidl-conversions | 8.0.1 | BSD-2-Clause | [Paketquelle](https://www.npmjs.com/package/webidl-conversions/v/8.0.1) |
| webworkify | 1.5.0 | MIT | [Paketquelle](https://www.npmjs.com/package/webworkify/v/1.5.0) |
| whatwg-mimetype | 5.0.0 | MIT | [Paketquelle](https://www.npmjs.com/package/whatwg-mimetype/v/5.0.0) |
| whatwg-url | 17.3.0 | MIT | [Paketquelle](https://www.npmjs.com/package/whatwg-url/v/17.3.0) |
| which | 2.0.2 | ISC | [Paketquelle](https://www.npmjs.com/package/which/v/2.0.2) |
| why-is-node-running | 3.2.1 | MIT | [Paketquelle](https://www.npmjs.com/package/why-is-node-running/v/3.2.1) |
| xml-name-validator | 5.0.0 | Apache-2.0 | [Paketquelle](https://www.npmjs.com/package/xml-name-validator/v/5.0.0) |
| xmlchars | 2.2.0 | MIT | [Paketquelle](https://www.npmjs.com/package/xmlchars/v/2.2.0) |
| yallist | 3.1.1 | ISC | [Paketquelle](https://www.npmjs.com/package/yallist/v/3.1.1) |
| zustand | 4.5.7 | MIT | [Paketquelle](https://www.npmjs.com/package/zustand/v/4.5.7) |

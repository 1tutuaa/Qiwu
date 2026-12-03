package com.campusdash.architecture;

import static com.tngtech.archunit.lang.syntax.ArchRuleDefinition.noClasses;

import com.tngtech.archunit.core.importer.ImportOption;
import com.tngtech.archunit.junit.AnalyzeClasses;
import com.tngtech.archunit.junit.ArchTest;
import com.tngtech.archunit.lang.ArchRule;

/** Spring MVC 各层的职责检查。 */
@AnalyzeClasses(packages = "com.campusdash", importOptions = ImportOption.DoNotIncludeTests.class)
class MvcArchitectureTest {
    @ArchTest
    static final ArchRule controllers_use_services =
            noClasses()
                    .that()
                    .haveSimpleName("CommerceController")
                    .should()
                    .dependOnClassesThat()
                    .resideInAnyPackage("..mapper..", "org.springframework.jdbc..");

    @ArchTest
    static final ArchRule services_are_independent_of_http =
            noClasses()
                    .that()
                    .resideInAPackage("..service..")
                    .should()
                    .dependOnClassesThat()
                    .resideInAnyPackage("..controller..", "jakarta.servlet..");

    @ArchTest
    static final ArchRule commerce_mappers_only_access_data =
            noClasses()
                    .that()
                    .resideInAPackage("..mapper.commerce..")
                    .should()
                    .dependOnClassesThat()
                    .resideInAnyPackage("..controller..", "..service..");
}
